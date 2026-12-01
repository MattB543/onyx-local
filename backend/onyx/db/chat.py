import json
import re
from collections.abc import Callable, Collection, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from io import BytesIO
from itertools import pairwise
from typing import IO, Any, Literal, NoReturn, Tuple
from urllib.parse import unquote
from uuid import UUID, uuid4

from pydantic import BaseModel, TypeAdapter
from sqlalchemy import (
    Integer,
    Row,
    String,
    Text,
    and_,
    any_,
    bindparam,
    case,
    cast,
    delete,
    desc,
    event,
    exists,
    false,
    func,
    literal,
    nullsfirst,
    or_,
    select,
    true,
    tuple_,
    update,
)
from sqlalchemy.dialects import postgresql
from sqlalchemy.exc import MultipleResultsFound
from sqlalchemy.orm import Session, aliased, joinedload, load_only, selectinload
from sqlalchemy.sql.expression import ColumnElement
from sqlalchemy.sql.selectable import CTE, LateralFromClause, Select

from onyx.agents.models import (
    CompactionCheckpoint,
    ExecutionStatus,
    InputSource,
    MessageDelivery,
    RunFailure,
    RunFailureKind,
    RunStatus,
)
from onyx.chat.errors import chat_error
from onyx.chat.mention_models import PickedSkillMessage, RecordedMention
from onyx.chat.models import (
    ChatBranch,
    HistoryLink,
    MessageRendering,
    PresentationMode,
    ResponseAncestry,
    SessionAncestor,
    read_message_rendering,
)
from onyx.configs.chat_configs import HARD_DELETE_CHATS
from onyx.configs.constants import (
    ANONYMOUS_USER_UUID,
    CHAT_ARTIFACT_FILE_ORIGINS,
    CHAT_ARTIFACT_INDEX_MAX_ATTEMPTS,
    CHAT_OUTPUT_FILE_ORIGINS,
    CHAT_SESSION_ID_FILE_METADATA_KEY,
    DEFAULT_PERSONA_ID,
    FileOrigin,
    MessageType,
)
from onyx.context.search.models import (
    InferenceSection,
    SavedSearchDoc,
    extract_image_url_from_metadata,
)
from onyx.context.search.models import SearchDoc as ServerSearchDoc
from onyx.db.document_set import require_document_set_access
from onyx.db.engine.sql_engine import get_session_with_current_tenant
from onyx.db.enums import (
    ChatArtifactIndexStatus,
    IncognitoRecordMode,
    UserFileStatus,
    record_mode_persists_content,
)
from onyx.db.models import (
    AcceptedChatInput,
    ChatArtifact,
    ChatArtifactVersion,
    ChatInput,
    ChatMessage,
    ChatMessage__SearchDoc,
    ChatResponseItem,
    ChatSession,
    ChatSessionSharedStatus,
    FileRecord,
    Persona,
    QuestionRequest,
    ScheduledTaskRun,
    StoredToolResult,
    Tool,
    ToolCall,
    User,
    UserFile,
)
from onyx.db.models import SearchDoc as DBSearchDoc
from onyx.db.persona import get_best_persona_id_for_user, user_can_access_persona
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.file_processing.file_types import PDF_MIME_TYPE
from onyx.file_store.constants import (
    AGENT_CHECKPOINT_FILE_PREFIX,
    ARTIFACT_TEXT_FILE_PREFIX,
    INCOGNITO_SESSION_METADATA_KEY,
)
from onyx.file_store.file_store import (
    FILE_SIZE_MISSING_SENTINEL,
    FileStore,
    get_default_file_store,
)
from onyx.file_store.models import FileDescriptor
from onyx.file_store.staging import delete_files_best_effort
from onyx.file_store.utils import (
    build_frontend_file_url,
    chat_image_gen_metadata,
    plaintext_file_name_for_id,
)
from onyx.indexing.models import ChatArtifactIndexInput
from onyx.llm.models import (
    AssistantMessage,
    GenerationRequestParams,
    TextContent,
    ThinkingContent,
)
from onyx.llm.models import ToolCall as AgentToolCall
from onyx.llm.override_models import LLMOverride, PromptOverride
from onyx.server.query_and_chat.models import (
    AUTO_PLACE_AFTER_LATEST_MESSAGE,
    ChatMessageDetail,
)
from onyx.server.query_and_chat.streaming_models import StreamingError
from onyx.tools.constants import (
    FILE_READER_TOOL_ID,
    IMAGE_GENERATION_TOOL_ID,
    PYTHON_TOOL_ID,
)
from onyx.tools.models import (
    FileReaderArguments,
    FileReadResult,
    IntegrationEntry,
    LlmPythonExecutionResult,
    ToolOptions,
)
from onyx.tools.tool_implementations.code_mode.models import CodeModeExecutionResult
from onyx.tools.tool_implementations.images.models import (
    FinalImageGenerationResponse,
    ImageGenerationArguments,
)
from onyx.tools.tool_implementations.sandbox.models import (
    ARTIFACT_CURSOR,
    ARTIFACT_TYPE_EXTENSIONS,
    ArtifactAtPath,
    ArtifactById,
    ArtifactCursor,
    ArtifactNotFound,
    ArtifactSort,
    ArtifactTarget,
    ArtifactVersionConflict,
    KeptTitle,
    LibraryListFilters,
    ListedArtifact,
    PublishedFile,
    PublishedFiles,
    PublishedFileView,
    SortOrder,
    artifact_type,
    artifact_url,
    published_display_path,
    shown_artifact,
)
from onyx.utils.logger import setup_logger
from onyx.utils.postgres_sanitization import sanitize_string

logger = setup_logger()

FILE_CLEANUP_BATCH_SIZE = 500
MAX_AGENT_HISTORY_RUNS = 512
MAX_AGENT_DEPTH = 8
MAX_CONVERSATION_MESSAGES = 8192
CHAT_RESPONSE_STATEMENT_TIMEOUT_MS = 30_000
CHAT_RESPONSE_LOCK_TIMEOUT_MS = 5_000


def visible_chat_messages_filter() -> ColumnElement[bool]:
    """Exclude context summaries from public chat history."""
    return ChatMessage.message_type != MessageType.SUMMARY


def session_descendants(root_id: UUID | None = None) -> CTE:
    """Map conversations to their policy-owning root for lifecycle queries."""
    roots = select(
        ChatSession.id, ChatSession.id.label("root_id"), ChatSession.time_created
    ).where(ChatSession.spawned_by_message_id.is_(None))
    if root_id is not None:
        roots = roots.where(ChatSession.id == root_id)
    descendants = roots.cte("session_descendants", recursive=True)
    # UNION stops traversal if corrupt ancestry repeats a row.
    return descendants.union(
        select(ChatSession.id, descendants.c.root_id, ChatSession.time_created)
        .select_from(ChatSession)
        .join(ChatMessage, ChatMessage.id == ChatSession.spawned_by_message_id)
        .join(descendants, ChatMessage.chat_session_id == descendants.c.id)
    )


def get_chat_session_by_id(
    chat_session_id: UUID,
    user_id: UUID | None,
    db_session: Session,
    include_deleted: bool = False,
    is_shared: bool = False,
    eager_load_persona: bool = False,
) -> ChatSession:
    stmt = select(ChatSession).where(
        ChatSession.id == chat_session_id, ChatSession.spawned_by_message_id.is_(None)
    )

    if eager_load_persona:
        stmt = stmt.options(
            joinedload(ChatSession.persona).options(
                selectinload(Persona.tools),
                selectinload(Persona.user_files),
                selectinload(Persona.document_sets),
                selectinload(Persona.attached_documents),
                selectinload(Persona.hierarchy_nodes),
            ),
            joinedload(ChatSession.project),
        )

    if is_shared:
        # Deleting does not unshare, so a shared reader must never see a tombstone.
        # `include_deleted` is for the owner/admin path only.
        stmt = stmt.where(
            ChatSession.shared_status == ChatSessionSharedStatus.PUBLIC,
            ChatSession.deleted.is_(False),
        )
    else:
        # if user_id is None, assume this is an admin who should be able
        # to view all chat sessions
        if user_id is not None:
            stmt = stmt.where(
                or_(ChatSession.user_id == user_id, ChatSession.user_id.is_(None))
            )

    result = db_session.execute(stmt)
    chat_session = result.scalar_one_or_none()

    if not chat_session:
        raise ValueError("Invalid Chat Session ID provided")

    if not include_deleted and chat_session.deleted:
        raise ValueError("Chat session has been deleted")

    return chat_session


def get_owned_chat_session(
    chat_session_id: UUID | str, user_id: UUID, db_session: Session
) -> ChatSession | None:
    """Read a root session with this exact owner, including deleted sessions."""
    return db_session.scalar(
        select(ChatSession).where(
            ChatSession.id == chat_session_id,
            ChatSession.user_id == user_id,
            ChatSession.spawned_by_message_id.is_(None),
        )
    )


def get_chat_session_for_user(
    db_session: Session, chat_session_id: UUID, user_id: UUID
) -> ChatSession | None:
    """The chat when it is the user's and is not deleted."""
    return db_session.scalar(
        select(ChatSession).where(
            ChatSession.id == chat_session_id,
            ChatSession.user_id == user_id,
            ChatSession.deleted.is_(False),
        )
    )


def get_chat_sessions_by_slack_thread_id(
    slack_thread_id: str,
    user_id: UUID | None,
    db_session: Session,
) -> Sequence[ChatSession]:
    stmt = select(ChatSession).where(
        ChatSession.slack_thread_id == slack_thread_id,
        ChatSession.spawned_by_message_id.is_(None),
    )
    if user_id is not None:
        stmt = stmt.where(
            or_(ChatSession.user_id == user_id, ChatSession.user_id.is_(None))
        )
    return db_session.scalars(stmt).all()


def get_chat_messages_in_time_range(
    *,
    db_session: Session,
    window_start: datetime,
    window_end: datetime,
    message_types: list[MessageType] | None = None,
    limit: int | None = None,
) -> list[ChatMessage]:
    """Fetch chat messages by time window across all sessions.

    Results are ordered for summarization quality:
    `chat_session_id`, then `time_sent`, then `id`.
    """
    stmt = (
        select(ChatMessage)
        .join(ChatSession, ChatSession.id == ChatMessage.chat_session_id)
        .where(
            ChatMessage.time_sent >= window_start,
            ChatMessage.time_sent < window_end,
            ChatSession.onyxbot_flow.is_(False),
            ChatSession.deleted.is_(False),
        )
        .order_by(
            ChatMessage.chat_session_id.asc(),
            ChatMessage.time_sent.asc(),
            ChatMessage.id.asc(),
        )
    )

    if message_types:
        stmt = stmt.where(ChatMessage.message_type.in_(message_types))
    if limit is not None:
        stmt = stmt.limit(limit)

    return list(db_session.scalars(stmt).all())


def get_incognito_session_ids_for_user(
    user_id: UUID, db_session: Session
) -> list[UUID]:
    return list(
        db_session.scalars(
            select(ChatSession.id).where(
                ChatSession.user_id == user_id,
                ChatSession.spawned_by_message_id.is_(None),
                ChatSession.incognito_record_mode.is_not(None),
            )
        )
    )


def content_persisting_sessions_filter() -> ColumnElement[bool]:
    """Ordinary chats plus incognito modes that persist content. Content-free
    sessions have no message content to show on any history surface."""
    persisting = [m for m in IncognitoRecordMode if m.persists_content]
    return ChatSession.incognito_record_mode.is_(
        None
    ) | ChatSession.incognito_record_mode.in_(persisting)


# Retrieves chat sessions by user
# Chat sessions do not include onyxbot flows
def not_a_scheduled_run_chat() -> ColumnElement[bool]:
    """Excludes the hidden chat that a scheduled task run made. The history
    list, chat search and delete-all leave those chats out."""
    return ~exists().where(ScheduledTaskRun.chat_session_id == ChatSession.id)


def get_chat_sessions_by_user(
    user_id: UUID | None,
    deleted: bool | None,
    db_session: Session,
    limit: int = 50,
    before: datetime | None = None,
    project_id: int | None = None,
    only_non_project_chats: bool = False,
    include_failed_chats: bool = False,
    exclude_incognito: bool = False,
    exclude_content_free: bool = False,
) -> list[ChatSession]:
    stmt = (
        select(ChatSession)
        .where(ChatSession.user_id == user_id)
        .where(ChatSession.spawned_by_message_id.is_(None))
        .where(ChatSession.onyxbot_flow.is_(False))
        .where(not_a_scheduled_run_chat())
        .order_by(desc(ChatSession.time_updated))
    )

    # The two exclusions are independent because the surfaces differ: the owner
    # sees none of their incognito sessions, while a workspace surface keeps the
    # full-history ones and drops only those with no content to show.
    if exclude_incognito:
        stmt = stmt.where(ChatSession.incognito_record_mode.is_(None))

    if exclude_content_free:
        stmt = stmt.where(content_persisting_sessions_filter())

    if deleted is not None:
        stmt = stmt.where(ChatSession.deleted == deleted)

    if before is not None:
        stmt = stmt.where(ChatSession.time_updated < before)

    if project_id is not None:
        stmt = stmt.where(ChatSession.project_id == project_id)
    elif only_non_project_chats:
        stmt = stmt.where(ChatSession.project_id.is_(None))

    # When filtering out failed chats, we apply the limit in Python after
    # filtering rather than in SQL, since the post-filter may remove rows.
    if limit and include_failed_chats:
        stmt = stmt.limit(limit)

    result = db_session.execute(stmt)
    chat_sessions = list(result.scalars().all())

    if not include_failed_chats and chat_sessions:
        # Filter out "failed" sessions (those with only SYSTEM messages)
        # using a separate efficient query instead of a correlated EXISTS
        # subquery, which causes full sequential scans of chat_message.
        leeway = datetime.now(timezone.utc) - timedelta(minutes=5)
        session_ids = [cs.id for cs in chat_sessions if cs.time_created < leeway]

        if session_ids:
            valid_session_ids_stmt = (
                select(ChatMessage.chat_session_id)
                .where(ChatMessage.chat_session_id.in_(session_ids))
                .where(ChatMessage.message_type != MessageType.SYSTEM)
                .distinct()
            )
            valid_session_ids = set(
                db_session.execute(valid_session_ids_stmt).scalars().all()
            )

            chat_sessions = [
                cs
                for cs in chat_sessions
                if cs.time_created >= leeway or cs.id in valid_session_ids
            ]

        if limit:
            chat_sessions = chat_sessions[:limit]

    return chat_sessions


def delete_orphaned_search_docs(db_session: Session) -> None:
    orphaned_docs = (
        db_session.query(DBSearchDoc)
        .outerjoin(ChatMessage__SearchDoc)
        .filter(ChatMessage__SearchDoc.chat_message_id.is_(None))
        .all()
    )
    for doc in orphaned_docs:
        db_session.delete(doc)
    db_session.commit()


def lock_chat_artifact_version_files(
    db_session: Session, *conditions: ColumnElement[bool]
) -> list[tuple[str, str | None, str | None]]:
    """(file_id, thumbnail_file_id, preview_file_id) of the artifact versions
    that match `conditions` (on ChatArtifactVersion and ChatArtifact), in
    version order. The version rows stay locked until the transaction ends.
    A delete reads a version's files with this in the transaction that
    removes the version, so a concurrent link_chat_file_preview waits, then
    finds no version and deletes its own copy."""
    return list(
        db_session.execute(
            select(
                ChatArtifactVersion.file_id,
                ChatArtifactVersion.thumbnail_file_id,
                ChatArtifactVersion.preview_file_id,
            )
            .join(ChatArtifact, ChatArtifact.id == ChatArtifactVersion.artifact_id)
            .where(*conditions)
            .order_by(ChatArtifactVersion.artifact_id, ChatArtifactVersion.version)
            .with_for_update(of=ChatArtifactVersion)
        ).tuples()
    )


def delete_chat_artifact_files(file_ids: Sequence[str]) -> None:
    """Delete the published files `file_ids` (ChatArtifactVersion.file_id),
    each with its version's thumbnail and preview PDF and its cached text,
    the file last: its delete cascades to its version, which links the
    others. The file's delete runs in the transaction that locked its version
    and found no linked file left (lock_chat_artifact_version_files), so a
    preview that an open links meanwhile is deleted too, or never linked. A
    failed delete keeps the file and version, so a later hard chat delete
    retries them all. Raises the first failure after it tries every file.

    This is the cleanup of one version. The search index holds one document
    for each artifact, not each version, so the callers that remove artifact
    rows delete them from the index after their commit
    (indexing/chat_artifact_index.py:delete_chat_artifacts_from_index)."""
    file_store = get_default_file_store()
    failures: list[Exception] = []
    for file_id in file_ids:
        try:
            tried: set[str] = set()
            while True:
                with get_session_with_current_tenant() as db_session:
                    linked = [
                        linked_file_id
                        for _, *linked_file_ids in lock_chat_artifact_version_files(
                            db_session, ChatArtifactVersion.file_id == file_id
                        )
                        for linked_file_id in linked_file_ids
                        if linked_file_id is not None
                    ]
                    kept = tried.intersection(linked)
                    if kept:
                        raise RuntimeError(
                            f"The file store kept the linked files {sorted(kept)}"
                        )
                    if not linked:
                        file_store.delete_file(
                            file_id=f"{ARTIFACT_TEXT_FILE_PREFIX}{file_id}",
                            error_on_missing=False,
                        )
                        file_store.delete_file(
                            file_id=file_id,
                            error_on_missing=False,
                            db_session=db_session,
                        )
                        break
                # Their deletes clear the version's links, so they run after
                # the lock ends.
                for linked_file_id in linked:
                    tried.add(linked_file_id)
                    file_store.delete_file(
                        file_id=linked_file_id, error_on_missing=False
                    )
        except Exception as e:
            logger.warning(
                "Could not delete published file %s or its thumbnail or preview",
                file_id,
                exc_info=True,
            )
            failures.append(e)
    if failures:
        raise failures[0]


def delete_messages_and_files_from_chat_session(
    chat_session_id: UUID, db_session: Session
) -> None:
    # The chat's published files, thumbnails and previews go before the
    # message files: a saved message lists a published file, whose delete
    # would drop the links to its thumbnail and preview. A failure stops the
    # delete, so the next hard delete finds what is left.
    delete_chat_artifact_files(
        db_session.scalars(
            select(ChatArtifactVersion.file_id)
            .join(ChatArtifact, ChatArtifact.id == ChatArtifactVersion.artifact_id)
            .where(ChatArtifact.chat_session_id == chat_session_id)
        ).all()
    )

    descendants = session_descendants(chat_session_id)
    messages_with_files = (
        db_session.execute(
            select(ChatMessage.id, ChatMessage.files).where(
                ChatMessage.chat_session_id.in_(select(descendants.c.id)),
            )
        )
        .tuples()
        .yield_per(FILE_CLEANUP_BATCH_SIZE)
    )

    file_store = get_default_file_store()
    for batch in messages_with_files.partitions():
        # User files have their own lifecycle.
        file_ids = [
            file_info["id"]
            for _, files in batch
            for file_info in files or []
            if not file_info.get("user_file_id") and file_info.get("id")
        ]
        # This chat's artifacts are gone, so a file that is still a version
        # or thumbnail belongs to another chat's artifact, which a replace
        # from this chat versioned; that chat's delete deletes it.
        kept = {
            file_id
            for row in db_session.execute(
                select(
                    ChatArtifactVersion.file_id, ChatArtifactVersion.thumbnail_file_id
                ).where(
                    or_(
                        ChatArtifactVersion.file_id.in_(file_ids),
                        ChatArtifactVersion.thumbnail_file_id.in_(file_ids),
                    )
                )
            )
            for file_id in row
        }
        # Fork: a raw chat upload that "Index for later" promoted is a user
        # file's blob now, although the message's descriptor has no
        # `user_file_id`; the user file's lifecycle deletes it.
        kept.update(
            db_session.scalars(
                select(UserFile.file_id).where(UserFile.file_id.in_(file_ids))
            ).all()
        )
        for file_id in file_ids:
            if file_id not in kept:
                file_store.delete_file(file_id=file_id, error_on_missing=False)
                # Fork: a raw chat upload's extracted text goes with it.
                file_store.delete_file(
                    file_id=plaintext_file_name_for_id(file_id),
                    error_on_missing=False,
                )

    checkpoint_files = db_session.scalars(
        select(FileRecord.file_id)
        .where(
            FileRecord.file_id.startswith(
                f"{AGENT_CHECKPOINT_FILE_PREFIX}{chat_session_id}/"
            )
        )
        .execution_options(yield_per=FILE_CLEANUP_BATCH_SIZE)
    )
    for file_id in checkpoint_files:
        file_store.delete_file(file_id=file_id, error_on_missing=False)

    # Delete ChatMessage records - CASCADE constraints will automatically handle:
    # - ChatMessage__StandardAnswer relationship records
    db_session.execute(
        delete(ChatMessage).where(
            ChatMessage.chat_session_id.in_(select(descendants.c.id))
        )
    )
    db_session.commit()

    delete_orphaned_search_docs(db_session)


def create_chat_session__no_commit(
    db_session: Session,
    description: str | None,
    user_id: UUID | None,
    persona_id: int | None,  # Can be none if temporary persona is used
    llm_override: LLMOverride | None = None,
    prompt_override: PromptOverride | None = None,
    onyxbot_flow: bool = False,
    slack_thread_id: str | None = None,
    project_id: int | None = None,
    incognito_record_mode: IncognitoRecordMode | None = None,
    session_id: UUID | None = None,
) -> ChatSession:
    """A chat session flushed into the caller's transaction."""
    chat_session = ChatSession(
        # Caller-supplied only for incognito, where uploads name the session
        # before it exists so the server can verify them.
        **({"id": session_id} if session_id is not None else {}),
        user_id=user_id,
        persona_id=persona_id,
        description=description,
        llm_override=llm_override,
        prompt_override=prompt_override,
        onyxbot_flow=onyxbot_flow,
        slack_thread_id=slack_thread_id,
        project_id=project_id,
        incognito_record_mode=incognito_record_mode,
    )
    db_session.add(chat_session)
    db_session.flush()
    return chat_session


def create_chat_session(
    db_session: Session,
    description: str | None,
    user_id: UUID | None,
    persona_id: int | None,  # Can be none if temporary persona is used
    llm_override: LLMOverride | None = None,
    prompt_override: PromptOverride | None = None,
    onyxbot_flow: bool = False,
    slack_thread_id: str | None = None,
    project_id: int | None = None,
    incognito_record_mode: IncognitoRecordMode | None = None,
    session_id: UUID | None = None,
) -> ChatSession:
    chat_session = create_chat_session__no_commit(
        db_session,
        description,
        user_id,
        persona_id,
        llm_override=llm_override,
        prompt_override=prompt_override,
        onyxbot_flow=onyxbot_flow,
        slack_thread_id=slack_thread_id,
        project_id=project_id,
        incognito_record_mode=incognito_record_mode,
        session_id=session_id,
    )
    db_session.commit()
    return chat_session


def duplicate_chat_session_for_user_from_slack(
    db_session: Session,
    user: User,
    chat_session_id: UUID,
) -> ChatSession:
    """
    This takes a chat session id for a session in Slack and:
    - Creates a new chat session in the DB
    - Tries to copy the persona from the original chat session
        (if it is available to the user clicking the button)
    - Sets the user to the given user (if provided)
    """
    try:
        chat_session = get_chat_session_by_id(
            chat_session_id=chat_session_id,
            user_id=None,
            db_session=db_session,
        )
    except ValueError:
        chat_session = None
    # Slack answers are owned by the mapped user (DMs, ephemeral replies) or by
    # the anonymous user (public channel replies). Any other owner is private.
    if chat_session is None or chat_session.user_id not in (
        None,
        user.id,
        UUID(ANONYMOUS_USER_UUID),
    ):
        raise OnyxError(
            OnyxErrorCode.SESSION_NOT_FOUND, "Invalid Chat Session ID provided"
        )
    if chat_session.incognito_record_mode is not None:
        raise ValueError("Incognito chat sessions cannot be duplicated")

    # This enforces permissions and sets a default
    new_persona_id = get_best_persona_id_for_user(
        db_session=db_session,
        user=user,
        persona_id=chat_session.persona_id,
    )

    return create_chat_session(
        db_session=db_session,
        user_id=user.id,
        persona_id=new_persona_id,
        # Set this to empty string so the frontend will force a rename
        description="",
        llm_override=chat_session.llm_override,
        prompt_override=chat_session.prompt_override,
        # Chat is in UI now so this is false
        onyxbot_flow=False,
        # Maybe we want this in the future to track if it was created from Slack
        slack_thread_id=None,
    )


def update_chat_session(
    db_session: Session,
    user_id: UUID | None,
    chat_session_id: UUID,
    description: str | None = None,
    sharing_status: ChatSessionSharedStatus | None = None,
) -> ChatSession:
    chat_session = get_chat_session_by_id(
        chat_session_id=chat_session_id, user_id=user_id, db_session=db_session
    )

    if chat_session.deleted:
        raise ValueError("Trying to rename a deleted chat session")

    # A title is conversation-derived, so a content-free session never stores
    # one. Enforced here rather than at each caller: auto-naming, manual
    # rename, and the patch endpoint all write through this.
    if description is not None and record_mode_persists_content(
        chat_session.incognito_record_mode
    ):
        chat_session.description = description
    if sharing_status is not None:
        chat_session.shared_status = sharing_status

    db_session.commit()

    return chat_session


def save_generated_chat_session_name(
    db_session: Session,
    user_id: UUID | None,
    chat_session_id: UUID,
    expected_name: str | None,
    name: str,
) -> bool:
    """Save a generated name only while the chat still has `expected_name`
    (None means no name yet), so a rename made during generation wins.
    Returns whether the name was saved."""
    if expected_name:
        name_unchanged = ChatSession.description == expected_name
    else:
        name_unchanged = or_(
            ChatSession.description.is_(None), ChatSession.description == ""
        )
    statement = (
        update(ChatSession)
        .where(
            ChatSession.id == chat_session_id,
            ChatSession.deleted.is_(False),
            name_unchanged,
        )
        .values(description=name)
        .returning(ChatSession.id)
    )
    if user_id is not None:
        statement = statement.where(ChatSession.user_id == user_id)
    saved_id = db_session.execute(statement).scalar_one_or_none()
    db_session.commit()
    return saved_id is not None


def delete_all_chat_sessions_for_user(
    user: User, db_session: Session, hard_delete: bool = HARD_DELETE_CHATS
) -> tuple[list[UUID], list[UUID]]:
    """Returns the ids of the chat sessions that were not deleted before, and
    the ids of the artifacts of every deleted chat, which the caller deletes
    from the search index after this commits."""
    user_id = user.id

    chat_sessions = (
        db_session.query(ChatSession)
        .filter(
            ChatSession.user_id == user_id,
            ChatSession.onyxbot_flow.is_(False),
            not_a_scheduled_run_chat(),
            ChatSession.spawned_by_message_id.is_(None),
        )
        .all()
    )
    chat_session_ids = [chat_session.id for chat_session in chat_sessions]
    newly_deleted_ids = [
        chat_session.id for chat_session in chat_sessions if not chat_session.deleted
    ]

    # Only the sessions read above: one that a concurrent request creates now
    # stays, instead of going without its cleanup.
    if hard_delete:
        artifact_ids: list[UUID] = []
        for chat_session_id in chat_session_ids:
            # Each cleanup commits, so a chat's artifacts stop indexing with
            # its own cleanup: a failed cleanup leaves the later chats indexed.
            artifact_ids += stop_indexing_chat_artifacts__no_commit(
                db_session, [chat_session_id]
            )
            delete_messages_and_files_from_chat_session(chat_session_id, db_session)
        db_session.execute(
            delete(ChatSession).where(ChatSession.id.in_(chat_session_ids))
        )
    else:
        artifact_ids = stop_indexing_chat_artifacts__no_commit(
            db_session, chat_session_ids
        )
        db_session.execute(
            update(ChatSession)
            .where(ChatSession.id.in_(chat_session_ids))
            .values(deleted=True)
        )

    db_session.commit()
    return newly_deleted_ids, artifact_ids


def delete_chat_session(
    user_id: UUID | None,
    chat_session_id: UUID,
    db_session: Session,
    include_deleted: bool = False,
    hard_delete: bool = HARD_DELETE_CHATS,
) -> list[UUID]:
    """Returns the ids of the chat's artifacts, which the caller deletes from
    the search index after this commits."""
    chat_session = get_chat_session_by_id(
        chat_session_id=chat_session_id,
        user_id=user_id,
        db_session=db_session,
        include_deleted=include_deleted,
    )

    if chat_session.deleted and not include_deleted:
        raise ValueError("Cannot delete an already deleted chat session")

    artifact_ids = stop_indexing_chat_artifacts__no_commit(
        db_session, [chat_session_id]
    )
    if hard_delete:
        delete_messages_and_files_from_chat_session(chat_session_id, db_session)
        db_session.execute(delete(ChatSession).where(ChatSession.id == chat_session_id))
    else:
        chat_session = get_chat_session_by_id(
            chat_session_id=chat_session_id, user_id=user_id, db_session=db_session
        )
        chat_session.deleted = True

    db_session.commit()
    return artifact_ids


def stop_indexing_chat_artifacts__no_commit(
    db_session: Session, chat_session_ids: Sequence[UUID]
) -> list[UUID]:
    """Mark the artifacts of chats being deleted REMOVED, since the caller
    deletes their documents from the index after the commit, and return their
    ids. The update waits for an indexing task that is writing one of them
    (it holds the row), so the index delete comes after that write."""
    if not chat_session_ids:
        return []
    return list(
        db_session.scalars(
            update(ChatArtifact)
            .where(ChatArtifact.chat_session_id.in_(chat_session_ids))
            .values(index_status=ChatArtifactIndexStatus.REMOVED, index_attempts=0)
            .returning(ChatArtifact.id)
        )
    )


def get_chat_sessions_older_than(
    days_old: float, db_session: Session, limit: int | None = None
) -> list[tuple[UUID | None, UUID]]:
    """
    Retrieves chat sessions whose last activity is older than a specified number of days.

    "Last activity" is the time of the most recent message in the session, so an
    old session that is still being used is retained. Sessions without any messages
    fall back to their creation time.

    Args:
        days_old: The number of days to consider as "old".
        db_session: The database session.
        limit: Optional cap on the number of sessions returned. When set, the
            oldest sessions are returned first so callers can drain the backlog
            in bounded batches without loading every matching row at once.

    Returns:
        A list of tuples, where each tuple contains the user_id (can be None) and the chat_session_id of an old chat session.
    """

    cutoff_time = datetime.now(tz=timezone.utc) - timedelta(days=days_old)
    descendants = session_descendants()
    last_activity = func.greatest(
        func.max(ChatMessage.time_sent), func.max(descendants.c.time_created)
    )
    stmt = (
        select(ChatSession.user_id, ChatSession.id)
        .join(descendants, descendants.c.root_id == ChatSession.id)
        .outerjoin(ChatMessage, ChatMessage.chat_session_id == descendants.c.id)
        .where(ChatSession.spawned_by_message_id.is_(None))
        .group_by(ChatSession.id, ChatSession.user_id)
        .having(last_activity < cutoff_time)
    )
    if limit is not None:
        stmt = stmt.order_by(last_activity.asc()).limit(limit)
    old_sessions: Sequence[Row[Tuple[UUID | None, UUID]]] = db_session.execute(
        stmt
    ).fetchall()

    # convert old_sessions to a conventional list of tuples
    returned_sessions: list[tuple[UUID | None, UUID]] = [
        (user_id, session_id) for user_id, session_id in old_sessions
    ]

    return returned_sessions


def get_chat_message(
    chat_message_id: int,
    user_id: UUID | None,
    db_session: Session,
) -> ChatMessage:
    stmt = (
        select(ChatMessage)
        .join(ChatSession, ChatSession.id == ChatMessage.chat_session_id)
        .where(
            ChatMessage.id == chat_message_id,
            ChatSession.spawned_by_message_id.is_(None),
            visible_chat_messages_filter(),
        )
    )

    result = db_session.execute(stmt)
    chat_message = result.scalar_one_or_none()

    if not chat_message:
        raise ValueError("Invalid Chat Message specified")

    chat_user = chat_message.chat_session.user
    expected_user_id = chat_user.id if chat_user is not None else None

    if expected_user_id != user_id:
        logger.error(
            "User %s tried to fetch a chat message that does not belong to them",
            user_id,
        )
        raise ValueError("Chat message does not belong to user")

    return chat_message


def get_chat_session_by_message_id(
    db_session: Session,
    message_id: int,
) -> ChatSession:
    """
    Should only be used for Slack
    Get the chat session associated with a specific message ID
    Note: this ignores permission checks.
    """
    stmt = (
        select(ChatMessage)
        .join(ChatSession, ChatSession.id == ChatMessage.chat_session_id)
        .where(
            ChatMessage.id == message_id,
            ChatSession.spawned_by_message_id.is_(None),
            visible_chat_messages_filter(),
        )
    )

    result = db_session.execute(stmt)
    chat_message = result.scalar_one_or_none()

    if chat_message is None:
        raise ValueError(
            f"Unable to find chat session associated with message ID: {message_id}"
        )

    return chat_message.chat_session


def get_chat_messages_by_sessions(
    chat_session_ids: list[UUID],
    user_id: UUID | None,
    db_session: Session,
    skip_permission_check: bool = False,
    prefetch_response_items: bool = False,
) -> Sequence[ChatMessage]:
    if not skip_permission_check:
        for chat_session_id in chat_session_ids:
            get_chat_session_by_id(
                chat_session_id=chat_session_id, user_id=user_id, db_session=db_session
            )
    stmt = (
        select(ChatMessage)
        .options(
            selectinload(ChatMessage.search_docs),
        )
        .join(ChatSession, ChatSession.id == ChatMessage.chat_session_id)
        .where(
            ChatSession.spawned_by_message_id.is_(None), visible_chat_messages_filter()
        )
        .where(ChatMessage.chat_session_id.in_(chat_session_ids))
        .order_by(nullsfirst(ChatMessage.parent_message_id))
    )
    if prefetch_response_items:
        stmt = stmt.options(selectinload(ChatMessage.response_items))
    return db_session.execute(stmt).scalars().all()


def add_chats_to_session_from_slack_thread(
    db_session: Session,
    slack_chat_session_id: UUID,
    new_chat_session_id: UUID,
) -> None:
    """Copy displayed conversation content and commit the new message tree."""
    source_session = db_session.get(ChatSession, slack_chat_session_id)
    if source_session and source_session.incognito_record_mode is not None:
        raise ValueError("Incognito chat sessions cannot be duplicated")
    new_root_message = get_or_create_root_message(
        chat_session_id=new_chat_session_id,
        db_session=db_session,
    )

    for chat_message in get_chat_messages_by_sessions(
        chat_session_ids=[slack_chat_session_id],
        user_id=None,  # Ignore user permissions for this
        db_session=db_session,
        skip_permission_check=True,
        prefetch_response_items=True,
    ):
        if chat_message.message_type == MessageType.SYSTEM:
            continue
        reasoning = get_chat_message_reasoning(chat_message)
        new_root_message = create_new_chat_message(
            db_session=db_session,
            chat_session_id=new_chat_session_id,
            parent_message=new_root_message,
            message=chat_message.message,
            files=chat_message.files,
            error=chat_message.error,
            token_count=chat_message.token_count,
            message_type=chat_message.message_type,
            reasoning_tokens=reasoning,
            commit=False,
        )
    db_session.commit()


def add_search_docs_to_chat_message(
    chat_message_id: int, search_doc_ids: list[int], db_session: Session
) -> None:
    """
    Link SearchDocs to a ChatMessage by creating entries in the chat_message__search_doc junction table.

    Args:
        chat_message_id: The ID of the chat message
        search_doc_ids: List of search document IDs to link
        db_session: The database session
    """
    for search_doc_id in search_doc_ids:
        chat_message_search_doc = ChatMessage__SearchDoc(
            chat_message_id=chat_message_id, search_doc_id=search_doc_id
        )
        db_session.add(chat_message_search_doc)


def add_search_docs_to_tool_call(
    tool_call_id: int, search_doc_ids: list[int], db_session: Session
) -> None:
    """
    Link SearchDocs to a ToolCall by creating entries in the tool_call__search_doc junction table.

    Args:
        tool_call_id: The ID of the tool call
        search_doc_ids: Search document IDs to link, in the order the tool
            returned them (stored as each link's position)
        db_session: The database session
    """
    from onyx.db.models import ToolCall__SearchDoc

    for position, search_doc_id in enumerate(search_doc_ids):
        tool_call_search_doc = ToolCall__SearchDoc(
            tool_call_id=tool_call_id,
            search_doc_id=search_doc_id,
            position=position,
        )
        db_session.add(tool_call_search_doc)


def get_chat_messages_by_session(
    chat_session_id: UUID,
    user_id: UUID | None,
    db_session: Session,
    skip_permission_check: bool = False,
    prefetch_top_two_level_tool_calls: bool = True,
    prefetch_message_details: bool = False,
    # Only the session replay reads tool call search docs; building chat
    # history for a new message does not, so it skips this load.
    prefetch_tool_call_search_docs: bool = False,
    # Load only these messages (one page of the session); None loads all.
    message_ids: Collection[int] | None = None,
    # Also a subagent's session, which the caller authorized through its root
    agent_session: bool = False,
) -> list[ChatMessage]:
    if not skip_permission_check:
        # bug if we ever call this expecting the permission check to not be skipped
        get_chat_session_by_id(
            chat_session_id=chat_session_id, user_id=user_id, db_session=db_session
        )

    stmt = (
        select(ChatMessage)
        .join(ChatSession, ChatSession.id == ChatMessage.chat_session_id)
        .where(visible_chat_messages_filter())
        .where(ChatMessage.chat_session_id == chat_session_id)
        .order_by(nullsfirst(ChatMessage.parent_message_id))
    )
    if not agent_session:
        stmt = stmt.where(ChatSession.spawned_by_message_id.is_(None))
    if message_ids is not None:
        stmt = stmt.where(ChatMessage.id.in_(message_ids))

    if prefetch_message_details:
        stmt = stmt.options(
            selectinload(ChatMessage.response_items),
            selectinload(ChatMessage.chat_message_feedbacks),
            selectinload(ChatMessage.search_docs),
        )

    # This should handle both the top level tool calls and deep research
    # If there are future nested agents, this can be extended.
    if prefetch_top_two_level_tool_calls:
        # Load tool_calls and their direct children (one level deep), and on
        # request their search docs
        tool_call_loads = [selectinload(ToolCall.tool_call_children)]
        if prefetch_tool_call_search_docs:
            tool_call_loads.append(selectinload(ToolCall.search_docs))
        stmt = stmt.options(
            selectinload(ChatMessage.tool_calls).options(*tool_call_loads)
        )
        result = db_session.scalars(stmt).unique().all()
    else:
        result = db_session.scalars(stmt).all()

    return list(result)


def get_chat_message_page_ids(
    chat_session_id: UUID,
    db_session: Session,
    limit: int,
    before_message_id: int | None = None,
    waiting_reply_ids: Collection[int] = (),
) -> tuple[set[int], bool]:
    """One page of a session's current branch, for paged loading.

    The page holds the last `limit` messages of the current branch (the chain
    of `latest_child_message_id` from the root), or of the part of it before
    `before_message_id`. It also holds every child of those messages, so a
    branch switcher and multi-model replies have their siblings, including the
    siblings of the first message of the next, newer page.

    The latest page also reaches back to the question of each of
    `waiting_reply_ids` that is on the branch, or a reply to it.

    Returns the message ids and whether the branch has older messages. A
    `before_message_id` that is not on the current branch gives an empty page.
    """
    rows = db_session.execute(
        select(
            ChatMessage.id,
            ChatMessage.parent_message_id,
            ChatMessage.latest_child_message_id,
        )
        .where(ChatMessage.chat_session_id == chat_session_id)
        .where(visible_chat_messages_filter())
    ).all()

    latest_child_by_id: dict[int, int | None] = {}
    parent_by_id: dict[int, int | None] = {}
    children_by_parent: dict[int, list[int]] = {}
    root_id: int | None = None
    for message_id, parent_id, latest_child_id in rows:
        latest_child_by_id[message_id] = latest_child_id
        parent_by_id[message_id] = parent_id
        if parent_id is None:
            root_id = message_id
        else:
            children_by_parent.setdefault(parent_id, []).append(message_id)

    branch: list[int] = []
    next_id = root_id
    while next_id is not None and next_id in latest_child_by_id:
        branch.append(next_id)
        next_id = latest_child_by_id[next_id]

    if before_message_id is not None:
        # The branch changed since the client loaded this message.
        if before_message_id not in branch:
            return set(), False
        branch = branch[: branch.index(before_message_id)]

    start = max(len(branch) - limit, 0)
    if before_message_id is None and waiting_reply_ids:
        positions = {message_id: index for index, message_id in enumerate(branch)}
        start = min(
            [start]
            + [
                positions[message_id]
                for reply_id in waiting_reply_ids
                for message_id in (parent_by_id.get(reply_id), reply_id)
                if message_id in positions
            ]
        )
    page = branch[start:]
    page_ids = set(page)
    for message_id in page:
        page_ids.update(children_by_parent.get(message_id, []))
    return page_ids, start > 0


# The artifacts that a write may change: those whose chat is not deleted.
_ARTIFACT_CHAT_NOT_DELETED = ChatArtifact.chat_session_id.in_(
    select(ChatSession.id).where(ChatSession.deleted.is_(False))
)
# An artifact's updated_at after a change: a change that waited on the row
# lock can have started before the one it waited for, so it never moves the
# time back.
_ARTIFACT_CHANGED_AT = func.greatest(ChatArtifact.updated_at, func.clock_timestamp())
# A change to an artifact's newest version or name: the indexing beat writes
# its document again.
_INDEX_PENDING = {"index_status": ChatArtifactIndexStatus.PENDING, "index_attempts": 0}


def _delete_versionless_artifacts(
    db_session: Session, *where: ColumnElement[bool]
) -> list[UUID]:
    """Delete the artifacts matching `where` that have no version, and return
    their ids. The lock waits for a concurrent publish of an artifact to
    commit, and the delete's new snapshot then sees its version."""
    db_session.execute(
        select(ChatArtifact.id)
        .where(*where)
        .order_by(ChatArtifact.id)
        .with_for_update()
    )
    return list(
        db_session.scalars(
            delete(ChatArtifact)
            .where(
                *where,
                ~select(ChatArtifactVersion.artifact_id)
                .where(ChatArtifactVersion.artifact_id == ChatArtifact.id)
                .exists(),
            )
            .returning(ChatArtifact.id)
        )
    )


def save_chat_artifact(
    content: bytes,
    *,
    name: str,
    mime_type: str,
    title: str | None | KeptTitle,
    thumbnail: bytes | None,
    preview_pdf: IO[bytes] | None,
    target: ArtifactTarget,
    expected_version: int | None = None,
    version_reason: str | None = None,
    rename: bool = False,
) -> PublishedFile:
    """Save a file that the model published as the next version of the
    artifact `target`: the root chat's artifact at a path, or an existing
    artifact, whose path stays, and which `rename` gives the name `name`.
    With `expected_version`, the save raises ArtifactVersionConflict, and
    keeps nothing, unless that is the artifact's newest available version
    (`_newest_available_version`) when the save holds the artifact's row
    lock; the new version is still the highest number plus one.
    An artifact that is gone, or whose chat is deleted, raises
    ArtifactNotFound. KeptTitle.NEWEST takes the title of that newest
    available version. `thumbnail` is a JPEG of the file's first page, and
    `preview_pdf` the PDF of a PowerPoint or Word file, which its preview
    serves. The file and its thumbnail get the artifact chat's access and
    file list, and its hard delete, as does the preview, which is served only
    through the file; a new artifact gets the chat's owner. An artifact row without a
    version is a deleted one: a save at its path replaces it with a new
    artifact and deletes its document from the search index after the
    commit, and a save by its ID raises ArtifactNotFound. A thumbnail or a
    preview that fails to save is left out. `name` is the file's name; the result has the
    artifact's name, which a rename sets. The artifact becomes PENDING for
    the search index; the caller sends its indexing task after this returns
    (indexing/chat_artifact_index.py:send_chat_artifact_index_tasks)."""
    # The index module imports this one.
    from onyx.indexing.chat_artifact_index import delete_chat_artifacts_from_index

    file_store = get_default_file_store()
    file_id = str(uuid4())

    def save_rendered(kind: str, save: Callable[[], str]) -> str | None:
        try:
            return save()
        except Exception:
            logger.warning(
                "Could not save the %s of published file %s",
                kind,
                file_id,
                exc_info=True,
            )
            return None

    thumbnail_file_id = (
        None
        if thumbnail is None
        else save_rendered(
            "thumbnail",
            lambda: file_store.save_file(
                content=BytesIO(thumbnail),
                display_name=f"{name} thumbnail",
                file_origin=FileOrigin.CHAT_ARTIFACT_THUMBNAIL,
                file_type="image/jpeg",
            ),
        )
    )
    preview_file_id = (
        None
        if preview_pdf is None
        else save_rendered("preview", lambda: save_chat_file_preview(preview_pdf, name))
    )
    saved: list[tuple[UUID, UUID, str, str | None, int, str | None]] = []
    stale_ids: list[UUID] = []

    def add_version(db_session: Session) -> None:
        # The upsert or update locks the artifact's row until the commit, so
        # concurrent publishes of one artifact take turns, and the next
        # statements read the versions they committed.
        locked: Row[tuple[UUID, UUID, str, str | None]] | None
        if isinstance(target, ArtifactAtPath):
            # A row without a version is what a delete that stopped after its
            # files leaves (delete_chat_artifact). The publish takes a new
            # artifact ID, so no link of the deleted artifact opens the new
            # file.
            stale_ids.extend(
                _delete_versionless_artifacts(
                    db_session,
                    ChatArtifact.chat_session_id == target.chat_session_id,
                    ChatArtifact.path == target.path,
                )
            )
            locked = db_session.execute(
                postgresql.insert(ChatArtifact)
                .values(
                    chat_session_id=target.chat_session_id,
                    user_id=select(ChatSession.user_id)
                    .where(ChatSession.id == target.chat_session_id)
                    .scalar_subquery(),
                    path=target.path,
                )
                .on_conflict_do_update(
                    index_elements=[ChatArtifact.chat_session_id, ChatArtifact.path],
                    set_={"updated_at": _ARTIFACT_CHANGED_AT, **_INDEX_PENDING},
                )
                .returning(
                    ChatArtifact.id,
                    ChatArtifact.chat_session_id,
                    ChatArtifact.path,
                    ChatArtifact.name,
                )
            ).one()
        else:
            locked = db_session.execute(
                update(ChatArtifact)
                .where(
                    ChatArtifact.id == target.artifact_id,
                    _ARTIFACT_CHAT_NOT_DELETED,
                    # A row without a version is a deleted artifact (as above).
                    select(ChatArtifactVersion.artifact_id)
                    .where(ChatArtifactVersion.artifact_id == ChatArtifact.id)
                    .exists(),
                )
                .values(
                    updated_at=_ARTIFACT_CHANGED_AT,
                    **_INDEX_PENDING,
                    **({"name": name} if rename else {}),
                )
                .returning(
                    ChatArtifact.id,
                    ChatArtifact.chat_session_id,
                    ChatArtifact.path,
                    ChatArtifact.name,
                )
            ).one_or_none()
            if locked is None:
                raise ArtifactNotFound(target.artifact_id)
        newest = _newest_available_version()
        if expected_version is not None:
            current = db_session.scalar(
                select(newest.c.version)
                .select_from(ChatArtifact)
                .join(newest, true())
                .where(ChatArtifact.id == locked.id)
            )
            if current != expected_version:
                raise ArtifactVersionConflict(current or 0)
        version = db_session.execute(
            postgresql.insert(ChatArtifactVersion)
            .from_select(
                [
                    "artifact_id",
                    "version",
                    "file_id",
                    "title",
                    "thumbnail_file_id",
                    "preview_file_id",
                    "version_reason",
                ],
                select(
                    literal(locked.id),
                    func.coalesce(func.max(ChatArtifactVersion.version), 0) + 1,
                    literal(file_id),
                    select(newest.c.title)
                    .select_from(ChatArtifact)
                    .join(newest, true())
                    .where(ChatArtifact.id == locked.id)
                    .scalar_subquery()
                    if title is KeptTitle.NEWEST
                    else literal(title, Text()),
                    literal(thumbnail_file_id, String()),
                    literal(preview_file_id, String()),
                    literal(version_reason, Text()),
                ).where(ChatArtifactVersion.artifact_id == locked.id),
            )
            .returning(ChatArtifactVersion.version, ChatArtifactVersion.title)
        ).one()
        saved.append(
            (
                locked.id,
                locked.chat_session_id,
                locked.path,
                locked.name,
                version.version,
                version.title,
            )
        )

    try:
        with get_session_with_current_tenant() as db_session:
            # save_file commits the session once, after it writes the file
            # record. The rows go in that transaction after the record, so
            # the upload holds no lock.
            event.listen(db_session, "before_commit", add_version, once=True)
            file_store.save_file(
                content=BytesIO(content),
                display_name=name,
                file_origin=FileOrigin.CHAT_ARTIFACT,
                file_type=mime_type,
                file_id=file_id,
                db_session=db_session,
            )
        if not saved:
            raise RuntimeError(
                f"save_file did not commit the session for published file {file_id}"
            )
    except BaseException:
        delete_files_best_effort(
            [
                rendered_file_id
                for rendered_file_id in (thumbnail_file_id, preview_file_id)
                if rendered_file_id is not None
            ],
            "unpublished thumbnail and preview",
        )
        raise
    delete_chat_artifacts_from_index(stale_ids)
    [(saved_artifact_id, chat_id, saved_path, saved_name, version, saved_title)] = saved
    return PublishedFile(
        file_id=file_id,
        artifact_id=saved_artifact_id,
        version=version,
        chat_id=chat_id,
        name=saved_name or name,
        title=saved_title,
        path=saved_path,
        size=len(content),
        mime_type=mime_type,
        thumbnail_file_id=thumbnail_file_id,
    )


def append_copied_artifact_version(
    source: ListedArtifact,
    *,
    artifact_id: UUID,
    name: str,
    rename: bool,
    title: str | None | KeptTitle,
    expected_version: int | None,
    version_reason: str | None,
) -> PublishedFile:
    """Copy the published file `source`, and its thumbnail and preview when
    it has them, into new file records, saved as the next version of the
    artifact `artifact_id` (save_chat_artifact, with its version check and
    its clean-up when the save fails). The file store has no copy, so the
    copy holds the file and its thumbnail in memory, as a publish does, and
    reads the preview through a temporary file. A thumbnail or a preview
    that fails to read is left out. The caller checks the user's access to
    the file."""
    file_store = get_default_file_store()
    with get_session_with_current_tenant() as db_session:
        rendered_file_ids = db_session.execute(
            select(
                ChatArtifactVersion.thumbnail_file_id,
                ChatArtifactVersion.preview_file_id,
            ).where(ChatArtifactVersion.file_id == source.file_id)
        ).one_or_none()

    def read_rendered(rendered_file_id: str | None) -> IO[bytes] | None:
        if rendered_file_id is None:
            return None
        try:
            return file_store.read_file(rendered_file_id, mode="b", use_tempfile=True)
        except Exception:
            logger.warning(
                "Could not read the file %s rendered from published file %s",
                rendered_file_id,
                source.file_id,
                exc_info=True,
            )
            return None

    thumbnail_file_id, preview_file_id = rendered_file_ids or (None, None)
    thumbnail = read_rendered(thumbnail_file_id)
    preview = read_rendered(preview_file_id)
    try:
        return save_chat_artifact(
            file_store.read_file(source.file_id).read(),
            name=name,
            mime_type=source.mime_type,
            title=title,
            thumbnail=None if thumbnail is None else thumbnail.read(),
            preview_pdf=preview,
            target=ArtifactById(artifact_id=artifact_id),
            expected_version=expected_version,
            version_reason=version_reason,
            rename=rename,
        )
    finally:
        for rendered in (thumbnail, preview):
            if rendered is not None:
                rendered.close()


def delete_unpublished_chat_artifacts(
    published: Sequence[PublishedFile],
) -> list[UUID]:
    """Delete the files, thumbnails and previews of a publish that failed
    (delete_chat_artifact_files), then the artifacts that they leave without a
    version, so a failed publish sets no artifact's first publish or version
    numbers. Returns the ids of the deleted artifacts, which the caller
    deletes from the search index."""
    try:
        delete_chat_artifact_files([file.file_id for file in published])
    except Exception:
        # A kept file keeps its version, so its artifact stays below and a
        # hard chat delete retries it.
        logger.warning(
            "Kept unpublished files whose delete failed: %s",
            [file.file_id for file in published],
        )
    artifact_ids = sorted({file.artifact_id for file in published if file.artifact_id})
    if not artifact_ids:
        return []
    with get_session_with_current_tenant() as db_session:
        deleted = _delete_versionless_artifacts(
            db_session, ChatArtifact.id.in_(artifact_ids)
        )
        # An artifact that keeps versions may have been indexed with a
        # deleted one; the beat indexes it again.
        db_session.execute(
            update(ChatArtifact)
            .where(ChatArtifact.id.in_(artifact_ids))
            .values(**_INDEX_PENDING)
        )
        db_session.commit()
    return sorted(deleted)


def delete_chat_artifact(artifact_id: UUID) -> int:
    """Hard-delete the artifact `artifact_id`: each version's thumbnail,
    preview and file, oldest first (delete_chat_artifact_files, the cleanup of one
    version; a file's delete removes its version row), then the artifact
    row, and return the number of versions deleted (0 when the artifact is
    gone). It holds the artifact's row lock throughout, so a concurrent
    publish of the artifact waits, and then makes a new artifact at its
    path: no link of the deleted artifact opens other content. Raises the
    first failed file delete and stops there, so the newest version stays
    with the artifact and a later publish never reuses a deleted version's
    number. Cleanup of the whole artifact, which is not a version's, runs
    after this removes the row. The caller checks the user's access."""
    with get_session_with_current_tenant() as db_session:
        if (
            db_session.scalar(
                select(ChatArtifact.id)
                .where(ChatArtifact.id == artifact_id)
                .with_for_update()
            )
            is None
        ):
            return 0
        versions = db_session.scalars(
            select(ChatArtifactVersion.file_id)
            .where(ChatArtifactVersion.artifact_id == artifact_id)
            .order_by(ChatArtifactVersion.version)
        ).all()
        for version_file_id in versions:
            delete_chat_artifact_files([version_file_id])
        db_session.execute(delete(ChatArtifact).where(ChatArtifact.id == artifact_id))
        db_session.commit()
    return len(versions)


def save_chat_file_preview(pdf: IO[bytes], file_name: str) -> str:
    """Save `pdf`, the preview PDF of the chat file named `file_name`, as a
    new file record, and return its ID. The caller links it to the file's
    row (save_chat_artifact, link_chat_file_preview)."""
    return get_default_file_store().save_file(
        content=pdf,
        display_name=f"{file_name} preview",
        file_origin=FileOrigin.CHAT_FILE_PREVIEW,
        file_type=PDF_MIME_TYPE,
    )


def get_chat_file_preview_row(
    db_session: Session, file_id: str
) -> tuple[ChatArtifactVersion | UserFile, UUID] | None:
    """The row whose preview PDF link serves the chat file `file_id` (its
    preview row), and the ID of the user who owns the file: its artifact version and the
    artifact's user, else the oldest of its user files that is not being
    deleted (several user files can share one file) and that file's user.
    None when no row owns the file, or the row has no user."""
    version = db_session.execute(
        select(ChatArtifactVersion, ChatArtifact.user_id)
        .join(ChatArtifact, ChatArtifact.id == ChatArtifactVersion.artifact_id)
        .where(ChatArtifactVersion.file_id == file_id)
    ).first()
    if version is not None:
        return version[0], version[1]
    user_file = db_session.scalars(
        select(UserFile)
        .where(
            UserFile.file_id == file_id,
            UserFile.status != UserFileStatus.DELETING,
        )
        .order_by(UserFile.id)
        .limit(1)
    ).first()
    if user_file is None or user_file.user_id is None:
        return None
    return user_file, user_file.user_id


def link_chat_file_preview(
    db_session: Session,
    preview_row: ChatArtifactVersion | UserFile,
    preview_file_id: str,
) -> bool:
    """Link the preview PDF `preview_file_id` to the row `preview_row`
    (get_chat_file_preview_row), unless the row has one. False when it has
    one, or it is gone, or the user file is being deleted: the user file's
    delete reads the link before it deletes the files, and a version's
    delete holds its row lock (lock_chat_artifact_version_files), for which
    this waits. Commits."""
    if isinstance(preview_row, ChatArtifactVersion):
        statement = (
            update(ChatArtifactVersion)
            .where(
                ChatArtifactVersion.artifact_id == preview_row.artifact_id,
                ChatArtifactVersion.version == preview_row.version,
                ChatArtifactVersion.preview_file_id.is_(None),
            )
            .values(preview_file_id=preview_file_id)
            .returning(ChatArtifactVersion.file_id)
        )
    else:
        statement = (
            update(UserFile)
            .where(
                UserFile.id == preview_row.id,
                UserFile.preview_file_id.is_(None),
                UserFile.status != UserFileStatus.DELETING,
            )
            .values(preview_file_id=preview_file_id)
            .returning(UserFile.file_id)
        )
    linked = db_session.execute(statement).first() is not None
    db_session.commit()
    return linked


def rename_chat_artifact(db_session: Session, artifact_id: UUID, name: str) -> None:
    """Give the artifact `artifact_id` the name `name`, which every read of
    its name uses (_newest_available_version), and bump its updated_at as a
    publish does, which makes it PENDING for the search index. Its file
    records keep their names. An artifact that is gone, or whose chat is
    deleted, raises ArtifactNotFound. The caller checks the user's access
    and the name, commits, and sends its indexing task.

    A version title that is the artifact's old effective name only repeats
    the file name, so the rename clears it and the label shows the new
    name. It locks the artifact before its versions, as a delete does."""
    old = db_session.execute(
        select(ChatArtifact.name)
        .where(ChatArtifact.id == artifact_id, _ARTIFACT_CHAT_NOT_DELETED)
        .with_for_update()
    ).one_or_none()
    if old is None:
        raise ArtifactNotFound(artifact_id)
    db_session.execute(
        update(ChatArtifactVersion)
        .where(
            ChatArtifactVersion.artifact_id == artifact_id,
            ChatArtifactVersion.title
            == (
                old.name
                if old.name is not None
                else select(FileRecord.display_name)
                .where(FileRecord.file_id == ChatArtifactVersion.file_id)
                .scalar_subquery()
            ),
        )
        .values(title=None)
        .execution_options(synchronize_session=False)
    )
    db_session.execute(
        update(ChatArtifact)
        .where(ChatArtifact.id == artifact_id)
        .values(name=name, updated_at=_ARTIFACT_CHANGED_AT, **_INDEX_PENDING)
    )


def _newest_available_version(
    version: int | None = None, *, file_id: str | None = None, alias: str = "newest"
) -> LateralFromClause:
    """The newest version of the ChatArtifact row in the enclosing query
    whose object is not missing and whose record is a published file, or
    the version `version` or `file_id` when it is one, with its file record,
    as a LATERAL subquery named `alias` (one row, or none). Its `name` is
    the artifact's effective name, which every read of an artifact's name
    uses: the name that a rename gave the artifact, else the version's file
    name."""
    return (
        select(
            ChatArtifactVersion.version,
            ChatArtifactVersion.file_id,
            ChatArtifactVersion.title,
            ChatArtifactVersion.thumbnail_file_id,
            func.coalesce(
                ChatArtifact.name, FileRecord.display_name, ChatArtifactVersion.file_id
            ).label("name"),
            FileRecord.file_type,
            FileRecord.file_size,
        )
        .join(FileRecord, FileRecord.file_id == ChatArtifactVersion.file_id)
        .where(
            ChatArtifactVersion.artifact_id == ChatArtifact.id,
            FileRecord.file_origin == FileOrigin.CHAT_ARTIFACT,
            FileRecord.file_size.is_distinct_from(FILE_SIZE_MISSING_SENTINEL),
            true() if version is None else ChatArtifactVersion.version == version,
            true() if file_id is None else ChatArtifactVersion.file_id == file_id,
        )
        .order_by(ChatArtifactVersion.version.desc())
        .limit(1)
        .lateral(alias)
    )


def get_chat_published_files(
    chat_session_id: UUID, db_session: Session
) -> list[PublishedFileView]:
    """The artifacts that a chat owns, its subagents' artifacts included: the
    latest version of each, by the artifact's first publish. The list follows
    the owning chat, so it holds the versions that other chats add to these
    artifacts and leaves out the versions that this chat adds to other chats'
    artifacts. Versions whose object is missing are left out."""
    newest = _newest_available_version()
    rows = db_session.execute(
        select(ChatArtifact.id, ChatArtifact.chat_session_id, ChatArtifact.path, newest)
        .join(newest, true())
        .where(ChatArtifact.chat_session_id == chat_session_id)
        .order_by(ChatArtifact.created_at, ChatArtifact.id)
    ).all()
    return [_published_file_view(row) for row in rows]


def _published_file_view(row: Row) -> PublishedFileView:
    return PublishedFileView(
        file_id=row.file_id,
        artifact_id=row.id,
        version=row.version,
        chat_id=row.chat_session_id,
        name=row.name,
        title=row.title,
        path=row.path,
        # A file without a recorded size shows as 0.
        size=row.file_size or 0,
        mime_type=row.file_type,
        thumbnail_file_id=row.thumbnail_file_id,
    )


def get_chat_artifact_file(
    db_session: Session, artifact_id: UUID, version: int | None
) -> tuple[ChatSession, PublishedFileView] | None:
    """The chat that owns the artifact `artifact_id`, and the artifact's
    `version`, by default its newest available one, when the chat is not
    deleted and the version's object is not missing; else None. The caller
    checks that the user may open it."""
    newest = _newest_available_version(version)
    row = db_session.execute(
        select(
            ChatSession,
            ChatArtifact.id,
            ChatArtifact.chat_session_id,
            ChatArtifact.path,
            newest,
        )
        .join(ChatArtifact, ChatArtifact.chat_session_id == ChatSession.id)
        .join(newest, true())
        .where(ChatArtifact.id == artifact_id, ChatSession.deleted.is_(False))
    ).one_or_none()
    return None if row is None else (row.ChatSession, _published_file_view(row))


def _listable_chat(user_id: UUID) -> ColumnElement[bool]:
    """The chats whose published files the artifact tools reach: the user's
    own root chats that are not deleted. Never another user's chat, also not
    a public one; the owner's exact match leaves out chats without one."""
    return and_(
        ChatSession.user_id == user_id,
        ChatSession.deleted.is_(False),
        ChatSession.spawned_by_message_id.is_(None),
    )


def _listed_artifact(row: Row) -> ListedArtifact:
    return ListedArtifact(
        library_file_id=row.id,
        file_id=row.file_id,
        version_number=row.version,
        file_name=row.name,
        title=row.title,
        artifact_type=artifact_type(row.name),
        mime_type=row.file_type,
        # A file without a recorded size shows as 0.
        file_size_bytes=row.file_size or 0,
        created_at=row.created_at,
        modified_at=row.updated_at,
        chat_id=row.chat_session_id,
        chat_title=row.description,
        path=published_display_path(row.path),
        url=artifact_url(row.id, row.version),
    )


def _user_published_files(
    db_session: Session,
    user_id: UUID,
    *,
    chat_session_id: UUID | None,
    filters: LibraryListFilters,
) -> tuple[Select, LateralFromClause] | None:
    """The files that the model published in the user's listable chats
    (`_listable_chat`), only `chat_session_id`'s when set, that pass
    `filters`: one row for each artifact with its chat's title and its
    newest available version, the lateral `newest`, whose name (the
    artifact's effective name) the type filters use. None when
    `chat_session_id` is not a listable chat of the user."""
    listable = _listable_chat(user_id)
    if (
        chat_session_id is not None
        and db_session.scalar(
            select(ChatSession.id).where(ChatSession.id == chat_session_id, listable)
        )
        is None
    ):
        return None
    newest = _newest_available_version()
    # The text after the last dot of the name, as artifact_type reads it;
    # NULL without one.
    extension = func.lower(func.substring(newest.c.name, r"\.([^.]*)$"))
    statement = (
        select(
            ChatArtifact.id,
            ChatArtifact.path,
            ChatArtifact.created_at,
            ChatArtifact.updated_at,
            ChatArtifact.chat_session_id,
            ChatArtifact.index_status,
            ChatSession.description,
            newest,
        )
        .join(ChatSession, ChatSession.id == ChatArtifact.chat_session_id)
        .join(newest, true())
        .where(ChatArtifact.user_id == user_id, listable)
    )
    if chat_session_id is not None:
        statement = statement.where(ChatArtifact.chat_session_id == chat_session_id)
    if filters.created_after is not None:
        statement = statement.where(ChatArtifact.created_at >= filters.created_after)
    if filters.created_before is not None:
        statement = statement.where(ChatArtifact.created_at < filters.created_before)
    if filters.modified_after is not None:
        statement = statement.where(ChatArtifact.updated_at >= filters.modified_after)
    if filters.modified_before is not None:
        statement = statement.where(ChatArtifact.updated_at < filters.modified_before)
    if filters.include_file_types:
        statement = statement.where(extension.in_(filters.include_file_types))
    if filters.exclude_file_types:
        statement = statement.where(
            or_(extension.is_(None), extension.not_in(filters.exclude_file_types))
        )
    if filters.category == "other":
        statement = statement.where(
            or_(
                extension.is_(None),
                extension.not_in(
                    [ext for exts in ARTIFACT_TYPE_EXTENSIONS.values() for ext in exts]
                ),
            )
        )
    elif filters.category is not None:
        statement = statement.where(
            extension.in_(ARTIFACT_TYPE_EXTENSIONS[filters.category])
        )
    return statement, newest


def get_user_published_files(
    db_session: Session,
    user_id: UUID,
    *,
    chat_session_id: UUID | None,
    filters: LibraryListFilters,
    sort: ArtifactSort,
    sort_order: SortOrder,
    limit: int,
    cursor: ArtifactCursor | None,
) -> list[tuple[ListedArtifact, ArtifactCursor]] | None:
    """Up to `limit` + 1 of the user's published files
    (`_user_published_files`), as a page shows them (`shown_artifact`), each
    with the cursor that starts after it, in `sort` order with the artifact
    ID as the tie-break. `modified_at` reads
    ix_chat_artifact_user_id_updated_at in order and stops at the limit; the
    other sorts read and sort all of the user's matching artifacts. An
    artifact that changes its sort key while the caller pages can move past
    the cursor or behind it. `name` and `size` use the newest available
    version. None when `chat_session_id` is not a listable chat of the
    user."""
    found = _user_published_files(
        db_session, user_id, chat_session_id=chat_session_id, filters=filters
    )
    if found is None:
        return None
    statement, newest = found
    key = {
        "created_at": ChatArtifact.created_at,
        "modified_at": ChatArtifact.updated_at,
        "name": newest.c.name,
        "size": func.coalesce(newest.c.file_size, 0),
    }[sort]
    descending = sort_order == "desc"
    statement = (
        statement.add_columns(key.label("sort_key"))
        .order_by(
            *(
                (key.desc(), ChatArtifact.id.desc())
                if descending
                else (key.asc(), ChatArtifact.id.asc())
            )
        )
        .limit(limit + 1)
    )
    if cursor is not None:
        position = tuple_(key, ChatArtifact.id)
        after = tuple_(literal(cursor.key), literal(cursor.artifact_id))
        statement = statement.where(
            position < after if descending else position > after
        )
    return [
        (
            shown_artifact(_listed_artifact(row)),
            ARTIFACT_CURSOR.validate_python(
                {
                    "sort": sort,
                    "sort_order": sort_order,
                    "key": row.sort_key,
                    "artifact_id": row.id,
                }
            ),
        )
        for row in db_session.execute(statement)
    ]


def get_user_artifact_search_candidates(
    db_session: Session,
    user_id: UUID,
    *,
    chat_session_id: UUID | None,
    filters: LibraryListFilters,
    artifact_ids: Collection[UUID] | None,
    term_sets: Sequence[Sequence[str]],
    limit: int,
) -> list[tuple[UUID, tuple[bool, ...]]] | None:
    """Up to `limit` of the user's published files that a search reaches
    (`_user_published_files`), only `artifact_ids` when set, latest change
    (publish or rename) first from ix_chat_artifact_user_id_updated_at: the ID of each, and for
    each of `term_sets` whether every term is in the file's name, its title
    or its chat's title, in any case; an empty term set matches no file.
    None when `chat_session_id` is not a listable chat of the user."""
    found = _user_published_files(
        db_session, user_id, chat_session_id=chat_session_id, filters=filters
    )
    if found is None:
        return None
    statement, newest = found
    statement = (
        statement.with_only_columns(
            ChatArtifact.id,
            *(
                (
                    and_(
                        *(
                            or_(
                                newest.c.name.icontains(term, autoescape=True),
                                newest.c.title.icontains(term, autoescape=True),
                                ChatSession.description.icontains(
                                    term, autoescape=True
                                ),
                            )
                            for term in terms
                        )
                    )
                    if terms
                    else false()
                ).label(f"terms_{index}")
                for index, terms in enumerate(term_sets)
            ),
        )
        .order_by(ChatArtifact.updated_at.desc(), ChatArtifact.id.desc())
        .limit(limit)
    )
    if artifact_ids is not None:
        statement = statement.where(ChatArtifact.id.in_(artifact_ids))
    return [
        (row[0], tuple(bool(matched) for matched in row[1:]))
        for row in db_session.execute(statement)
    ]


def get_user_published_files_by_id(
    db_session: Session,
    user_id: UUID,
    artifact_ids: Collection[UUID],
    *,
    chat_session_id: UUID | None,
    filters: LibraryListFilters,
) -> dict[UUID, tuple[ListedArtifact, bool]]:
    """The files of `artifact_ids` that are still among the user's
    published files (`_user_published_files`), as a page shows them
    (`shown_artifact`), each with whether its newest version is in the
    search index (`ChatArtifactIndexStatus.INDEXED`)."""
    found = _user_published_files(
        db_session, user_id, chat_session_id=chat_session_id, filters=filters
    )
    if found is None or not artifact_ids:
        return {}
    statement, _ = found
    return {
        row.id: (
            shown_artifact(_listed_artifact(row)),
            row.index_status == ChatArtifactIndexStatus.INDEXED,
        )
        for row in db_session.execute(
            statement.where(ChatArtifact.id.in_(artifact_ids))
        )
    }


def get_user_published_file(
    db_session: Session,
    user_id: UUID,
    *,
    file_id: str | None = None,
    artifact_id: UUID | None = None,
    version: int | None = None,
) -> ListedArtifact | None:
    """The published file `file_id`, any version of its artifact, or else
    the artifact `artifact_id`'s `version`, by default its newest available
    one, when it is in a listable chat of the user (`_listable_chat`) and its
    object is not missing; else None. Any other file, such as a thumbnail or
    an upload, is None. Its name, path and chat title are not cut
    (shown_artifact cuts them for a result). It has
    the artifact's latest_version_number, its newest available version."""
    newest = _newest_available_version(
        version, file_id=file_id if artifact_id is None else None
    )
    latest = _newest_available_version(alias="latest")
    row = db_session.execute(
        select(
            ChatArtifact.id,
            ChatArtifact.path,
            ChatArtifact.created_at,
            ChatArtifact.updated_at,
            ChatArtifact.chat_session_id,
            ChatSession.description,
            newest,
            latest.c.version.label("latest_version"),
        )
        .join(ChatSession, ChatSession.id == ChatArtifact.chat_session_id)
        .join(newest, true())
        .join(latest, true())
        .where(
            ChatArtifact.id
            == (
                select(ChatArtifactVersion.artifact_id)
                .where(ChatArtifactVersion.file_id == file_id)
                .scalar_subquery()
                if artifact_id is None
                else artifact_id
            ),
            ChatArtifact.user_id == user_id,
            _listable_chat(user_id),
        )
    ).one_or_none()
    if row is None:
        return None
    artifact = _listed_artifact(row)
    artifact.latest_version_number = row.latest_version
    return artifact


def start_chat_artifact_indexing(
    db_session: Session, artifact_id: UUID
) -> ChatArtifactIndexInput | Literal["remove", "skip"]:
    """The indexing task's pickup of the artifact, committed before the slow
    work, as consume_user_file_processing_attempt counts a user file's:
    - "skip": it is not PENDING, or this pickup is past
      CHAT_ARTIFACT_INDEX_MAX_ATTEMPTS and marked it FAILED.
    - "remove": it is gone, or it has nothing to index: its chat is deleted
      (a publish raced the delete; it becomes REMOVED), or no version is
      available (the beat retries it until it is FAILED). The pickup stays
      counted, and the caller deletes it from the index.
    - Otherwise one pickup is counted, and the input to index comes back."""
    # The update locks the row first, so the read below and the pickup see
    # the same publish.
    picked = db_session.execute(
        update(ChatArtifact)
        .where(
            ChatArtifact.id == artifact_id,
            ChatArtifact.index_status == ChatArtifactIndexStatus.PENDING,
        )
        .values(
            index_attempts=ChatArtifact.index_attempts + 1,
            index_status=case(
                (
                    ChatArtifact.index_attempts + 1 > CHAT_ARTIFACT_INDEX_MAX_ATTEMPTS,
                    ChatArtifactIndexStatus.FAILED,
                ),
                else_=ChatArtifact.index_status,
            ),
        )
        .returning(
            ChatArtifact.index_status,
            ChatArtifact.index_attempts,
            ChatArtifact.updated_at,
        )
    ).one_or_none()
    if picked is None:
        exists_now = db_session.scalar(
            select(ChatArtifact.id).where(ChatArtifact.id == artifact_id)
        )
        db_session.rollback()
        return "skip" if exists_now is not None else "remove"
    if picked.index_status == ChatArtifactIndexStatus.FAILED:
        db_session.commit()
        return "skip"
    newest = _newest_available_version()
    row = db_session.execute(
        select(
            ChatArtifact.created_at,
            ChatSession.deleted,
            # fastapi-users declares email as a plain str.
            User.__table__.c.email,
            newest,
        )
        .join(ChatSession, ChatSession.id == ChatArtifact.chat_session_id)
        .join(User, ChatArtifact.user_id == User.id)
        .outerjoin(newest, true())
        .where(ChatArtifact.id == artifact_id)
    ).one()
    if row.deleted:
        db_session.execute(
            update(ChatArtifact)
            .where(ChatArtifact.id == artifact_id)
            .values(index_status=ChatArtifactIndexStatus.REMOVED)
        )
    db_session.commit()
    if row.deleted or row.file_id is None:
        return "remove"
    return ChatArtifactIndexInput(
        artifact_id=artifact_id,
        updated_at=picked.updated_at,
        index_attempts=picked.index_attempts,
        created_at=row.created_at,
        owner_email=row.email,
        link=artifact_url(artifact_id, row.version),
        file_id=row.file_id,
        file_name=row.name,
        file_size=row.file_size or 0,
        title=row.title,
    )


def lock_chat_artifact_for_indexing_nowait(
    db_session: Session, indexed: ChatArtifactIndexInput
) -> bool:
    """Lock the artifact's row while the indexing task writes its document,
    so a delete of the artifact or its chat waits for the write. False when
    the artifact is gone, its chat is deleted, or a publish or a newer pickup
    changed it since this pickup (the newer one writes). Raises
    OperationalError when another transaction holds the row."""
    return (
        db_session.execute(
            select(ChatArtifact.id)
            .join(ChatSession, ChatSession.id == ChatArtifact.chat_session_id)
            .where(
                ChatArtifact.id == indexed.artifact_id,
                ChatArtifact.updated_at == indexed.updated_at,
                ChatArtifact.index_attempts == indexed.index_attempts,
                ChatSession.deleted.is_(False),
            )
            .with_for_update(of=ChatArtifact, nowait=True)
        ).first()
        is not None
    )


def mark_chat_artifact_indexed__no_commit(
    db_session: Session, indexed: ChatArtifactIndexInput
) -> None:
    """Mark the artifact INDEXED. The caller holds the row lock of
    lock_chat_artifact_for_indexing_nowait, which found the row unchanged
    since the pickup."""
    db_session.execute(
        update(ChatArtifact)
        .where(ChatArtifact.id == indexed.artifact_id)
        .values(index_status=ChatArtifactIndexStatus.INDEXED)
    )


def fetch_pending_chat_artifact_ids(db_session: Session, limit: int) -> list[UUID]:
    """At most `limit` PENDING artifacts, from ix_chat_artifact_index_pending."""
    return list(
        db_session.scalars(
            select(ChatArtifact.id)
            .where(ChatArtifact.index_status == ChatArtifactIndexStatus.PENDING)
            .order_by(ChatArtifact.id)
            .limit(limit)
        )
    )


def check_indexed_chat_artifacts_exist(db_session: Session) -> bool:
    """Whether any published file has a search document, so internal search
    has something to find without connectors or user files."""
    return bool(
        db_session.scalar(
            select(
                exists().where(
                    ChatArtifact.index_status == ChatArtifactIndexStatus.INDEXED
                )
            )
        )
    )


def flag_chat_artifacts_for_reindex__no_commit(db_session: Session) -> None:
    """Make every artifact that is not REMOVED PENDING with no attempts, so
    the indexing beat writes each into the index that an embedding model swap
    made PRESENT. The reset attempts also stop a task that picked the
    artifact up for the old index from writing it
    (lock_chat_artifact_for_indexing_nowait)."""
    db_session.execute(
        update(ChatArtifact)
        .where(
            ChatArtifact.index_status != ChatArtifactIndexStatus.REMOVED,
            or_(
                ChatArtifact.index_status != ChatArtifactIndexStatus.PENDING,
                ChatArtifact.index_attempts != 0,
            ),
        )
        .values(**_INDEX_PENDING)
    )


def get_or_create_root_message(
    chat_session_id: UUID,
    db_session: Session,
) -> ChatMessage:
    try:
        root_message: ChatMessage | None = (
            db_session.query(ChatMessage)
            .filter(
                ChatMessage.chat_session_id == chat_session_id,
                ChatMessage.parent_message_id.is_(None),
            )
            .one_or_none()
        )
    except MultipleResultsFound:
        raise Exception(
            "Multiple root messages found for chat session. Data inconsistency detected."
        )

    if root_message is not None:
        return root_message
    else:
        new_root_message = ChatMessage(
            chat_session_id=chat_session_id,
            parent_message_id=None,
            latest_child_message_id=None,
            message="",
            token_count=0,
            message_type=MessageType.SYSTEM,
        )
        db_session.add(new_root_message)
        db_session.commit()
        return new_root_message


def configure_response_transaction__no_commit(session: Session) -> None:
    """Bound database waits while a response holds its execution lease."""
    session.execute(
        select(
            func.set_config(
                "statement_timeout",
                str(CHAT_RESPONSE_STATEMENT_TIMEOUT_MS),
                True,
            )
        )
    )
    session.execute(
        select(
            func.set_config(
                "lock_timeout",
                str(CHAT_RESPONSE_LOCK_TIMEOUT_MS),
                True,
            )
        )
    )


def reserve_chat_response_ids(
    db_session: Session,
    chat_session_id: UUID,
    parent_message_id: int,
    model_display_names: list[str],
) -> list[int]:
    """Reserve assistant responses and select the last response as the active branch.

    Pending sends without a target were submitted while this turn prepared.
    """
    if not model_display_names:
        raise ValueError("At least one response model is required")
    configure_response_transaction__no_commit(db_session)
    # Queue submission and response reservation share the session-first lock order.
    db_session.execute(
        select(ChatSession.id)
        .where(ChatSession.id == chat_session_id)
        .with_for_update(key_share=True)
    )
    # A new turn resumes a queue that Stop paused.
    db_session.execute(
        update(ChatSession)
        .where(
            ChatSession.id == chat_session_id,
            ChatSession.queue_paused_at.is_not(None),
        )
        .values(queue_paused_at=None)
    )
    reserved: list[ChatMessage] = []
    for display_name in model_display_names:
        msg = ChatMessage(
            chat_session_id=chat_session_id,
            parent_message_id=parent_message_id,
            latest_child_message_id=None,
            message="Response was terminated prior to completion, try regenerating.",
            token_count=15,
            message_type=MessageType.ASSISTANT,
            model_display_name=display_name,
        )
        db_session.add(msg)
        reserved.append(msg)

    # Flush to assign IDs without committing yet
    db_session.flush()

    # Point parent's latest_child to the last reserved message
    parent = (
        db_session.query(ChatMessage)
        .filter(ChatMessage.id == parent_message_id)
        .first()
    )
    if parent:
        parent.latest_child_message_id = reserved[-1].id

    # Sends that arrived while this turn prepared go to its selected response.
    db_session.execute(
        update(ChatInput)
        .where(
            ChatInput.recipient_session_id == chat_session_id,
            ChatInput.source == InputSource.HUMAN,
            ChatInput.delivery == MessageDelivery.SEND,
            ChatInput.target_response_id.is_(None),
        )
        .values(target_response_id=reserved[-1].id)
    )

    db_session.commit()
    return [message.id for message in reserved]


def set_response_model_names__no_commit(
    db_session: Session, model_display_names: dict[int, str]
) -> None:
    """Name the models of responses reserved before their models were selected."""
    for response_id, display_name in model_display_names.items():
        db_session.execute(
            update(ChatMessage)
            .where(ChatMessage.id == response_id)
            .values(model_display_name=display_name)
        )


# Tool options are user input stored on the chat and loaded with it, so their
# size is bounded before anything reads or stores them.
MAX_TOOL_OPTIONS_ITEMS = 1000
MAX_TOOL_OPTIONS_BYTES = 64 * 1024


def _raise_tool_options_too_large() -> NoReturn:
    raise OnyxError(
        OnyxErrorCode.PAYLOAD_TOO_LARGE,
        "The tool options are too large to save",
    )


def set_chat_session_tool_options__no_commit(
    db_session: Session,
    chat_session_id: UUID,
    tool_options: ToolOptions,
    user: User,
) -> ToolOptions | None:
    """Save the fields set on `tool_options`; unset fields keep their saved values.

    A chat that keeps no content stores no options, because search filters
    carry user choices such as tag values. Returns the stored options, or
    None when the chat stores none.
    """
    chat_session = db_session.get(ChatSession, chat_session_id)
    if chat_session is None or not record_mode_persists_content(
        chat_session.incognito_record_mode
    ):
        return None
    filters = tool_options.internal_search_filters
    item_lists = [
        tool_options.allowed,
        *(
            entry.actions
            for entry in tool_options.allowed or []
            if isinstance(entry, IntegrationEntry)
        ),
        filters.source_type if filters else None,
        filters.document_set if filters else None,
        filters.tags if filters else None,
    ]
    if any(len(items) > MAX_TOOL_OPTIONS_ITEMS for items in item_lists if items):
        _raise_tool_options_too_large()
    require_document_set_access(
        db_session, filters.document_set if filters else None, user
    )
    changes = tool_options.model_dump(include=tool_options.model_fields_set)
    saved = chat_session.tool_options
    if (
        saved is not None
        and ToolOptions.model_validate(saved.model_dump() | changes) == saved
    ):
        return saved
    # Merge under the row lock, so a concurrent save keeps the fields it set.
    db_session.refresh(chat_session, with_for_update=True)
    current = chat_session.tool_options or ToolOptions()
    merged = ToolOptions.model_validate(current.model_dump() | changes)
    if len(merged.model_dump_json().encode()) > MAX_TOOL_OPTIONS_BYTES:
        _raise_tool_options_too_large()
    chat_session.tool_options = merged
    return chat_session.tool_options


def set_preferred_response(
    db_session: Session,
    user_message_id: int,
    preferred_assistant_message_id: int,
) -> None:
    """Mark one assistant response as the user's preferred choice in a multi-model turn.

    Also advances ``latest_child_message_id`` so the preferred response becomes
    the active branch for any subsequent messages in the conversation.

    Args:
        db_session: Active database session.
        user_message_id: Primary key of the ``USER``-type ``ChatMessage`` whose
            preferred response is being set.
        preferred_assistant_message_id: Primary key of the ``ASSISTANT``-type
            ``ChatMessage`` to prefer. Must be a direct child of ``user_message_id``
            in the same chat session.

    Raises:
        ValueError: If either message is not found, if ``user_message_id`` does not
            refer to a USER message, or if the preferred response is not an
            ASSISTANT child in the same chat session.
    """
    user_msg = db_session.get(ChatMessage, user_message_id)
    if user_msg is None:
        raise ValueError(f"User message {user_message_id} not found")
    if (
        user_msg.message_type != MessageType.USER
        or user_msg.chat_session.spawned_by_message_id is not None
    ):
        raise ValueError(f"Message {user_message_id} is not a user message")

    assistant_msg = db_session.get(ChatMessage, preferred_assistant_message_id)
    if assistant_msg is None:
        raise ValueError(
            f"Assistant message {preferred_assistant_message_id} not found"
        )
    if assistant_msg.message_type != MessageType.ASSISTANT:
        raise ValueError(
            f"Message {preferred_assistant_message_id} is not an assistant message"
        )
    if assistant_msg.chat_session_id != user_msg.chat_session_id:
        raise ValueError(
            f"Assistant message {preferred_assistant_message_id} is not in the same chat session as user message {user_message_id}"
        )
    if assistant_msg.parent_message_id != user_message_id:
        raise ValueError(
            f"Assistant message {preferred_assistant_message_id} is not a child of user message {user_message_id}"
        )

    user_msg.preferred_response_id = preferred_assistant_message_id
    user_msg.latest_child_message_id = preferred_assistant_message_id
    db_session.commit()


def adopt_branch_of_message(
    chat_session_id: UUID,
    message_id: int,
    db_session: Session,
) -> bool:
    """Put ``message_id`` on the session's mainline, the chain that follows
    each message's ``latest_child_message_id``.

    A client names a new message's parent from the branch it shows, and its
    branch switches (the message pager) may not have reached the server yet.
    Each ancestor's latest child is pointed down the path to the message. A
    user message's preferred response moves with its latest child, as in
    ``set_preferred_response``.

    Only flushes. The caller's next commit persists the switch: in a send,
    creating the user message (or reserving the reply of a regeneration),
    after which a later failure keeps it. A send rejected before that point
    rolls it back with its session.

    Returns False, changing nothing, unless the message and every ancestor up
    to the root exist in the session, without a cycle.
    """
    # The path from the message up to the root, validated before any change.
    path: list[ChatMessage] = []
    visited: set[int] = set()
    message_id_on_path: int | None = message_id
    while message_id_on_path is not None:
        node = db_session.get(ChatMessage, message_id_on_path)
        if (
            node is None
            or node.chat_session_id != chat_session_id
            or node.id in visited
        ):
            return False
        path.append(node)
        visited.add(node.id)
        message_id_on_path = node.parent_message_id

    repointed: list[ChatMessage] = []
    for child, parent in pairwise(path):
        if parent.latest_child_message_id != child.id:
            parent.latest_child_message_id = child.id
            if parent.preferred_response_id is not None:
                parent.preferred_response_id = child.id
            repointed.append(parent)

    db_session.flush()
    # A loaded relationship does not follow its foreign key, and the mainline
    # walk reads the relationship.
    for parent in repointed:
        db_session.expire(parent, ["latest_child_message", "preferred_response"])
    return True


def create_new_chat_message(
    chat_session_id: UUID,
    parent_message: ChatMessage,
    message: str,
    token_count: int,
    message_type: MessageType,
    db_session: Session,
    files: list[FileDescriptor] | None = None,
    mentions: list[RecordedMention] | None = None,
    skill_messages: list[PickedSkillMessage] | None = None,
    error: str | None = None,
    commit: bool = True,
    reserved_message_id: int | None = None,
    reasoning_tokens: str | None = None,
) -> ChatMessage:
    if reserved_message_id is not None:
        # Edit existing message
        existing_message = db_session.query(ChatMessage).get(reserved_message_id)
        if existing_message is None:
            raise ValueError(f"No message found with id {reserved_message_id}")

        existing_message.chat_session_id = chat_session_id
        existing_message.parent_message_id = parent_message.id
        existing_message.message = message
        existing_message.token_count = token_count
        existing_message.message_type = message_type
        existing_message.files = files
        existing_message.mentions = mentions or []
        existing_message.skill_messages = skill_messages or []
        existing_message.error = error
        existing_message.reasoning_tokens = reasoning_tokens
        new_chat_message = existing_message
    else:
        # Create new message
        new_chat_message = ChatMessage(
            chat_session_id=chat_session_id,
            parent_message_id=parent_message.id,
            latest_child_message_id=None,
            message=message,
            token_count=token_count,
            message_type=message_type,
            files=files,
            mentions=mentions or [],
            skill_messages=skill_messages or [],
            error=error,
            reasoning_tokens=reasoning_tokens,
        )
        db_session.add(new_chat_message)

    # Flush the session to get an ID for the new chat message
    db_session.flush()

    parent_message.latest_child_message_id = new_chat_message.id
    if commit:
        db_session.commit()

    return new_chat_message


_UUID_PATTERN = "^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$"


def get_chat_session_user_files(
    chat_session_id: UUID, db_session: Session
) -> list[UserFile]:
    """The user files that the chat's user messages attached, on every
    branch, in the order of their first message. Only file descriptors whose
    `user_file_id` is the UUID of an existing user file count."""
    descriptor = (
        func.jsonb_array_elements(
            case(
                (func.jsonb_typeof(ChatMessage.files) == "array", ChatMessage.files),
                else_=cast(literal("[]"), postgresql.JSONB),
            )
        )
        .table_valued("value")
        .lateral("descriptor")
    )
    raw_id = descriptor.c.value.op("->>", return_type=String)("user_file_id")
    user_file_id = case(
        (raw_id.op("~*")(_UUID_PATTERN), cast(raw_id, postgresql.UUID(as_uuid=True)))
    )
    first_messages = (
        select(
            user_file_id.label("user_file_id"),
            func.min(ChatMessage.id).label("message_id"),
        )
        .select_from(ChatMessage)
        .join(descriptor, true())
        .where(
            ChatMessage.chat_session_id == chat_session_id,
            ChatMessage.message_type == MessageType.USER,
        )
        .group_by(user_file_id)
        .subquery()
    )
    return list(
        db_session.scalars(
            select(UserFile)
            .join(first_messages, first_messages.c.user_file_id == UserFile.id)
            .order_by(first_messages.c.message_id, UserFile.id)
        )
    )


def set_as_latest_chat_message(
    chat_message: ChatMessage,
    user_id: UUID | None,
    db_session: Session,
) -> None:
    parent_message_id = chat_message.parent_message_id

    if parent_message_id is None:
        raise RuntimeError(
            f"Trying to set a latest message without parent, message id: {chat_message.id}"
        )

    parent_message = get_chat_message(
        chat_message_id=parent_message_id, user_id=user_id, db_session=db_session
    )

    parent_message.latest_child_message_id = chat_message.id

    db_session.commit()


def create_db_search_doc(
    server_search_doc: ServerSearchDoc,
    db_session: Session,
    commit: bool = True,
) -> DBSearchDoc:
    db_search_doc = DBSearchDoc(
        document_id=sanitize_string(server_search_doc.document_id),
        chunk_ind=server_search_doc.chunk_ind,
        semantic_id=sanitize_string(server_search_doc.semantic_identifier),
        link=(
            sanitize_string(server_search_doc.link)
            if server_search_doc.link is not None
            else None
        ),
        blurb=sanitize_string(server_search_doc.blurb),
        source_type=server_search_doc.source_type,
        boost=server_search_doc.boost,
        hidden=server_search_doc.hidden,
        doc_metadata=server_search_doc.metadata,
        is_relevant=server_search_doc.is_relevant,
        relevance_explanation=(
            sanitize_string(server_search_doc.relevance_explanation)
            if server_search_doc.relevance_explanation is not None
            else None
        ),
        score=server_search_doc.score or 0.0,
        match_highlights=[
            sanitize_string(h) for h in server_search_doc.match_highlights
        ],
        updated_at=server_search_doc.updated_at,
        primary_owners=(
            [sanitize_string(o) for o in server_search_doc.primary_owners]
            if server_search_doc.primary_owners is not None
            else None
        ),
        secondary_owners=(
            [sanitize_string(o) for o in server_search_doc.secondary_owners]
            if server_search_doc.secondary_owners is not None
            else None
        ),
        is_internet=server_search_doc.is_internet,
        image=(
            sanitize_string(server_search_doc.image)
            if server_search_doc.image is not None
            else None
        ),
    )

    db_session.add(db_search_doc)
    if commit:
        db_session.commit()
    else:
        db_session.flush()
    return db_search_doc


def get_db_search_doc_by_id(doc_id: int, db_session: Session) -> DBSearchDoc | None:
    """There are no safety checks here like user permission etc., use with caution"""
    search_doc = db_session.query(DBSearchDoc).filter(DBSearchDoc.id == doc_id).first()
    return search_doc


def get_db_search_doc_by_document_id(
    document_id: str, db_session: Session
) -> DBSearchDoc | None:
    """Get SearchDoc by document_id field. There are no safety checks here like user permission etc., use with caution"""
    search_doc = (
        db_session.query(DBSearchDoc)
        .filter(DBSearchDoc.document_id == document_id)
        .first()
    )
    return search_doc


def translate_db_search_doc_to_saved_search_doc(
    db_search_doc: DBSearchDoc,
    remove_doc_content: bool = False,
) -> SavedSearchDoc:
    return SavedSearchDoc(
        db_doc_id=db_search_doc.id,
        score=db_search_doc.score,
        document_id=db_search_doc.document_id,
        chunk_ind=db_search_doc.chunk_ind,
        semantic_identifier=db_search_doc.semantic_id,
        link=db_search_doc.link,
        blurb=db_search_doc.blurb if not remove_doc_content else "",
        source_type=db_search_doc.source_type,
        boost=db_search_doc.boost,
        hidden=db_search_doc.hidden,
        metadata=db_search_doc.doc_metadata if not remove_doc_content else {},
        match_highlights=(
            db_search_doc.match_highlights if not remove_doc_content else []
        ),
        relevance_explanation=db_search_doc.relevance_explanation,
        is_relevant=db_search_doc.is_relevant,
        updated_at=db_search_doc.updated_at if not remove_doc_content else None,
        primary_owners=db_search_doc.primary_owners if not remove_doc_content else [],
        secondary_owners=(
            db_search_doc.secondary_owners if not remove_doc_content else []
        ),
        is_internet=db_search_doc.is_internet,
        image=db_search_doc.image,
    )


def get_chat_message_reasoning(chat_message: ChatMessage) -> str | None:
    """Read displayed thinking from the accepted answer or latest partial output."""
    # Legacy responses have no recorded SDK steps.
    if chat_message.response_status is None:
        return chat_message.reasoning_tokens
    for item in sorted(
        chat_message.response_items,
        key=lambda item: item.step_index,
        reverse=True,
    ):
        if chat_message.response_status == RunStatus.COMPLETE and not item.is_answer:
            continue
        rendering = (
            read_message_rendering(item.rendering)
            if item.rendering is not None
            else MessageRendering()
        )
        if rendering.mode not in (PresentationMode.ANSWER, PresentationMode.RESEARCH):
            continue
        message = item.message
        if rendering.mode == PresentationMode.RESEARCH:
            return "".join(
                block.text
                for block in message.content
                if isinstance(block, (TextContent, ThinkingContent))
            )
        return message.thinking
    return None


def translate_db_message_to_chat_message_detail(
    chat_message: ChatMessage,
    remove_doc_content: bool = False,
) -> ChatMessageDetail:
    # Get current feedback if any
    current_feedback = None
    if chat_message.chat_message_feedbacks:
        latest_feedback = chat_message.chat_message_feedbacks[-1]
        if latest_feedback.is_positive is not None:
            current_feedback = "like" if latest_feedback.is_positive else "dislike"

    # Convert citations from {citation_num: db_doc_id} to {citation_num: document_id}
    converted_citations = None
    if chat_message.citations and chat_message.search_docs:
        # Build lookup map: db_doc_id -> document_id
        db_doc_id_to_document_id = {
            doc.id: doc.document_id for doc in chat_message.search_docs
        }

        converted_citations = {}
        for citation_num, db_doc_id in chat_message.citations.items():
            document_id = db_doc_id_to_document_id.get(db_doc_id)
            if document_id:
                converted_citations[citation_num] = document_id

    top_documents = [
        translate_db_search_doc_to_saved_search_doc(
            db_doc, remove_doc_content=remove_doc_content
        )
        for db_doc in chat_message.search_docs
    ]
    top_documents = sorted(
        top_documents, key=lambda doc: doc.score or 0.0, reverse=True
    )
    request_params = (
        GenerationRequestParams.model_validate(
            chat_message.request_params, extra="ignore"
        )
        if chat_message.request_params is not None
        else None
    )
    # A stop is not an error: the answer already ends with its reason
    stopped = (
        chat_message.response_status == RunStatus.CANCELLED
        and chat_message.response_failure is not None
        and chat_message.response_failure.kind
        in (
            RunFailureKind.DEADLINE,
            RunFailureKind.STOPPED_BY_USER,
            RunFailureKind.APPROVAL_EXPIRED,
        )
    )
    error_info = (
        None
        if stopped
        else chat_error(chat_message.response_failure)
        if chat_message.response_failure is not None
        else StreamingError(error=chat_message.error)
        if chat_message.error is not None
        else None
    )
    if error_info is not None and request_params is not None:
        error_info.details = {
            **(error_info.details or {}),
            "model": request_params.model_name,
            "provider": request_params.model_provider,
        }
    chat_msg_detail = ChatMessageDetail(
        chat_session_id=chat_message.chat_session_id,
        message_id=chat_message.id,
        parent_message=chat_message.parent_message_id,
        latest_child_message=chat_message.latest_child_message_id,
        message=chat_message.message,
        reasoning_tokens=get_chat_message_reasoning(chat_message),
        request_params=request_params,
        message_type=chat_message.message_type,
        context_docs=top_documents,
        citations=converted_citations,
        time_sent=chat_message.time_sent,
        files=chat_message.files or [],
        mentions=chat_message.mentions,
        error=error_info.error if error_info is not None else None,
        error_info=error_info,
        response_status=chat_message.response_status,
        current_feedback=current_feedback,
        processing_duration_seconds=chat_message.processing_duration_seconds,
        preferred_response_id=chat_message.preferred_response_id,
        model_display_name=chat_message.model_display_name,
    )

    return chat_msg_detail


def update_chat_session_updated_at_timestamp(
    chat_session_id: UUID, db_session: Session
) -> None:
    """
    Explicitly update the timestamp on a chat session without modifying other fields.
    This is useful when adding messages to a chat session to reflect recent activity.
    """

    # Direct SQL update to avoid loading the entire object if it's not already loaded
    db_session.execute(
        update(ChatSession)
        .where(ChatSession.id == chat_session_id)
        .values(time_updated=func.now())
    )
    # No commit - the caller is responsible for committing the transaction


def create_search_doc_from_inference_section(
    inference_section: InferenceSection,
    is_internet: bool,
    db_session: Session,
    score: float = 0.0,
    is_relevant: bool | None = None,
    relevance_explanation: str | None = None,
    commit: bool = False,
) -> DBSearchDoc:
    """Create a SearchDoc in the database from an InferenceSection."""

    db_search_doc = DBSearchDoc(
        document_id=inference_section.center_chunk.document_id,
        chunk_ind=inference_section.center_chunk.chunk_id,
        semantic_id=inference_section.center_chunk.semantic_identifier,
        link=(
            inference_section.center_chunk.source_links.get(0)
            if inference_section.center_chunk.source_links
            else None
        ),
        blurb=inference_section.center_chunk.blurb,
        source_type=inference_section.center_chunk.source_type,
        boost=inference_section.center_chunk.boost,
        hidden=inference_section.center_chunk.hidden,
        doc_metadata=inference_section.center_chunk.metadata,
        score=score,
        is_relevant=is_relevant,
        relevance_explanation=relevance_explanation,
        match_highlights=inference_section.center_chunk.match_highlights,
        updated_at=inference_section.center_chunk.updated_at,
        primary_owners=inference_section.center_chunk.primary_owners or [],
        secondary_owners=inference_section.center_chunk.secondary_owners or [],
        is_internet=is_internet,
        image=extract_image_url_from_metadata(inference_section.center_chunk.metadata),
    )

    db_session.add(db_search_doc)
    if commit:
        db_session.commit()
    else:
        db_session.flush()

    return db_search_doc


def create_search_doc_from_saved_search_doc(
    saved_search_doc: SavedSearchDoc,
) -> DBSearchDoc:
    """Convert SavedSearchDoc (server model) into DB SearchDoc with correct field mapping."""
    return DBSearchDoc(
        document_id=saved_search_doc.document_id,
        chunk_ind=saved_search_doc.chunk_ind,
        # Map Pydantic semantic_identifier -> DB semantic_id; ensure non-null
        semantic_id=saved_search_doc.semantic_identifier or "Unknown",
        link=saved_search_doc.link,
        blurb=saved_search_doc.blurb,
        source_type=saved_search_doc.source_type,
        boost=saved_search_doc.boost,
        hidden=saved_search_doc.hidden,
        # Map metadata -> doc_metadata (DB column name)
        doc_metadata=saved_search_doc.metadata,
        # SavedSearchDoc.score exists and defaults to 0.0
        score=saved_search_doc.score or 0.0,
        match_highlights=saved_search_doc.match_highlights,
        updated_at=saved_search_doc.updated_at,
        primary_owners=saved_search_doc.primary_owners,
        secondary_owners=saved_search_doc.secondary_owners,
        is_internet=saved_search_doc.is_internet,
        image=saved_search_doc.image,
        is_relevant=saved_search_doc.is_relevant,
        relevance_explanation=saved_search_doc.relevance_explanation,
    )


def update_db_session_with_messages(
    db_session: Session,
    chat_message_id: int,
    chat_session_id: UUID,
    message: str | None = None,
    message_type: str | None = None,
    token_count: int | None = None,
    error: str | None = None,
    update_parent_message: bool = True,
    files: list[FileDescriptor] | None = None,
    reasoning_tokens: str | None = None,
    commit: bool = False,
) -> ChatMessage:
    chat_message = (
        db_session.query(ChatMessage)
        .filter(
            ChatMessage.id == chat_message_id,
            ChatMessage.chat_session_id == chat_session_id,
        )
        .first()
    )
    if not chat_message:
        raise ValueError("Chat message with id not found")  # should never happen

    if message:
        chat_message.message = message
    if message_type:
        chat_message.message_type = MessageType(message_type)
    if token_count:
        chat_message.token_count = token_count
    if error:
        chat_message.error = error
    if files is not None:
        chat_message.files = files
    if reasoning_tokens is not None:
        chat_message.reasoning_tokens = reasoning_tokens

    if update_parent_message:
        parent_chat_message = (
            db_session.query(ChatMessage)
            .filter(ChatMessage.id == chat_message.parent_message_id)
            .first()
        )
        if parent_chat_message:
            parent_chat_message.latest_child_message_id = chat_message.id

    if commit:
        db_session.commit()
    else:
        db_session.flush()

    return chat_message


# =============================================================================
# CHAT HISTORY
# Reads the linear message chain of a chat session.
# =============================================================================


def create_chat_history_chain(
    chat_session_id: UUID,
    db_session: Session,
    prefetch_top_two_level_tool_calls: bool = True,
    prefetch_message_details: bool = False,
    # Optional id at which we finish processing
    stop_at_message_id: int | None = None,
) -> list[ChatMessage]:
    """Build the linear chain of messages without including the root message"""
    mainline_messages: list[ChatMessage] = []

    all_chat_messages = get_chat_messages_by_session(
        chat_session_id=chat_session_id,
        user_id=None,
        db_session=db_session,
        skip_permission_check=True,
        prefetch_top_two_level_tool_calls=prefetch_top_two_level_tool_calls,
        prefetch_message_details=prefetch_message_details,
    )

    if not all_chat_messages:
        root_message = get_or_create_root_message(
            chat_session_id=chat_session_id, db_session=db_session
        )
    else:
        root_message = all_chat_messages[0]
        if root_message.parent_message is not None:
            raise RuntimeError(
                "Invalid root message, unable to fetch valid chat message sequence"
            )

    current_message: ChatMessage | None = root_message
    previous_message: ChatMessage | None = None
    while current_message is not None:
        child_msg = current_message.latest_child_message

        # Break if at the end of the chain
        # or have reached the `final_id` of the submitted message
        if not child_msg or (
            stop_at_message_id and current_message.id == stop_at_message_id
        ):
            break
        current_message = child_msg

        if (
            current_message.message_type == MessageType.ASSISTANT
            and previous_message is not None
            and previous_message.message_type == MessageType.ASSISTANT
            and mainline_messages
        ):
            # Note that 2 user messages in a row is fine since this is often used for
            # adding custom prompts and reminders
            raise RuntimeError(
                "Invalid message chain, cannot have two assistant messages in a row"
            )
        else:
            mainline_messages.append(current_message)

        previous_message = current_message

    return mainline_messages


# --- Chat forking ("Branch from here") ---

_FORK_TITLE_MAX_LEN = 200
_FORK_UNTITLED_LABEL = "New Chat"


@dataclass(frozen=True)
class ForkResult:
    chat_session: ChatSession
    # Set only when the fork point was a USER message: the branch stops at its
    # parent and the client prefills the input bar with these. Only UserFile-
    # backed attachments are returned; raw uploads are counted as skipped.
    prefill_message: str | None = None
    prefill_files: list[FileDescriptor] = field(default_factory=list)
    prefill_skipped_file_count: int = 0


def _fork_title(description: str | None) -> str:
    return f"Branch of {description or _FORK_UNTITLED_LABEL}"[:_FORK_TITLE_MAX_LEN]


# The failure a branch shows for a response that had not finished in the
# source. Its execution state (owner, checkpoint) belongs to the source run.
_FORK_UNFINISHED_RESPONSE = "The response was not finished when the chat was branched."

# The ids that the chat runtime gives its messages embed the id of a chat
# message: `chat:<id>` (a question; also `chat:<id>:file:<file id>` and
# `chat:<id>:context`), `<id>:<step>` (one model generation of response <id>),
# `<id>:<step>:result:<call id>` (a tool result), `run:<id>:input:<n>` (the
# instruction of a child run). Responses saved before the shared runtime use
# `chat:<id>` and `chat:<id>:step:<n>...`.
_RUNTIME_MESSAGE_ID = re.compile(r"(chat:|run:)?([0-9]+)(:.*)?", re.DOTALL)
_RUNTIME_FILE_SUFFIX = ":file:"


def _fork_runtime_message_id(
    message_id: str | None,
    message_ids: dict[int, int],
    file_map: dict[str, str] | None = None,
) -> str | None:
    """The id that a runtime message of the source has in the branch, or None
    when the id does not name a copied chat message. `message_ids` maps the
    source's chat message ids to the branch's."""
    match = _RUNTIME_MESSAGE_ID.fullmatch(message_id or "")
    if match is None:
        return None
    new_id = message_ids.get(int(match.group(2)))
    if new_id is None:
        return None
    prefix, suffix = match.group(1) or "", match.group(3) or ""
    if prefix == "chat:" and suffix.startswith(_RUNTIME_FILE_SUFFIX) and file_map:
        file_id = suffix[len(_RUNTIME_FILE_SUFFIX) :]
        suffix = _RUNTIME_FILE_SUFFIX + file_map.get(file_id, file_id)
    return f"{prefix}{new_id}{suffix}"


def _fork_response_outcome(
    response: ChatMessage,
) -> tuple[RunStatus | None, RunFailure | None]:
    """The saved outcome of a response, as its copy in a branch records it. A
    response that never finished cannot be resumed in the branch (its
    checkpoint and its owner are bound to the source response), so its copy
    is a failed response, as upstream records an abandoned one."""
    status = response.response_status
    if status is None or status.is_terminal:
        return status, response.response_failure
    return RunStatus.ERROR, RunFailure(
        kind=RunFailureKind.EXECUTION, message=_FORK_UNFINISHED_RESPONSE
    )


def _fork_execution_status(status: ExecutionStatus | None) -> ExecutionStatus | None:
    """A generation or tool call that was still running in the source did not
    finish in the branch."""
    return ExecutionStatus.ERROR if status == ExecutionStatus.RUNNING else status


# Path of `build_frontend_file_url` / `build_full_frontend_file_url`.
_CHAT_FILE_URL_PATH = build_frontend_file_url("")
_CHAT_FILE_URL_ID = re.compile(re.escape(_CHAT_FILE_URL_PATH) + r"([^/?#\s]+)")
# The id segment stops here; a longer segment is a different id.
_CHAT_FILE_URL_ID_END = r"(?![0-9A-Za-z_%~-]|\.[0-9A-Za-z])"
# A chat-file URL inside free text. Markdown and punctuation can follow the id.
_CHAT_FILE_URL_ID_IN_TEXT = re.compile(
    re.escape(_CHAT_FILE_URL_PATH) + r"([0-9A-Za-z_%~-]+)" + _CHAT_FILE_URL_ID_END
)


# A decoded id goes to a database lookup, so it has to be a plain token: the
# driver raises on a NUL byte, and message text is free to spell `%00`.
_CHAT_FILE_ID_TOKEN = re.compile(r"[0-9A-Za-z_.~-]+")


def _decoded_chat_file_id(url_segment: str) -> str | None:
    """The file id a URL segment spells, or None when it is not a usable id."""
    file_id = unquote(url_segment)
    return file_id if _CHAT_FILE_ID_TOKEN.fullmatch(file_id) else None


def _file_id_from_chat_file_url(url: str) -> str | None:
    """The file id of a chat-file URL, without its query string or fragment."""
    match = _CHAT_FILE_URL_ID.search(url)
    return _decoded_chat_file_id(match.group(1)) if match else None


def _chat_file_ids_in_text(text: str | None) -> list[str]:
    """The file ids of the chat-file URLs in free text."""
    file_ids = (
        _decoded_chat_file_id(segment)
        for segment in _CHAT_FILE_URL_ID_IN_TEXT.findall(text or "")
    )
    return [file_id for file_id in file_ids if file_id is not None]


def _loads_json(text: str | None) -> Any:
    if not text:
        return None
    try:
        return json.loads(text)
    except ValueError:
        return None


def _argument_field(arguments: type[BaseModel], name: str) -> str:
    """The name of an argument that a tool's saved calls carry. Upstream
    generates each tool's schema from its arguments model (#17831-#17833), so
    the model is where a rename shows; one must fail loudly here, because a
    branch would otherwise keep pointing at the source chat's file."""
    if name not in arguments.model_fields:
        raise RuntimeError(f"{arguments.__name__} has no argument {name!r}")
    return name


def _reference_image_ids_field() -> str:
    return _argument_field(ImageGenerationArguments, "reference_image_file_ids")


def _file_reader_id_field() -> str:
    return _argument_field(FileReaderArguments, "file_id")


class _ForkFileRemap:
    """Points the references to copied files at the branch's copies.

    Only two forms are rewritten: a typed id value (a field that holds a file
    id) and the id segment of a chat-file URL path, relative or absolute. Other
    text that contains an id, and the query string or fragment of a URL, stay
    as they are.
    """

    def __init__(
        self,
        file_map: dict[str, str],
        published: dict[str, tuple[UUID, int]] | None = None,
    ) -> None:
        self._file_map = dict(file_map)
        # Source file id of a copied published file -> the branch's artifact
        # and the version that the copy got there (`_copy_fork_artifacts`).
        self._published = dict(published or {})

    def file_id(self, file_id: str) -> str:
        return self._file_map.get(file_id, file_id)

    def _url(self, match: re.Match[str]) -> str:
        # Decoded the same way discovery decodes it, so a link that got a copy
        # is always the link that is rewritten (any percent-encoded spelling).
        file_id = _decoded_chat_file_id(match.group(1))
        if file_id is None or file_id not in self._file_map:
            return match.group(0)
        return _CHAT_FILE_URL_PATH + self._file_map[file_id]

    def text(self, text: str | None) -> str | None:
        """Rewrite the chat-file URLs in free text."""
        if not text or not self._file_map:
            return text
        return _CHAT_FILE_URL_ID_IN_TEXT.sub(self._url, text)

    def json(self, value: Any) -> Any:
        """Rewrite the chat-file URLs in the strings of a JSON value."""
        if not self._file_map:
            return value
        if isinstance(value, str):
            return self.text(value)
        if isinstance(value, list):
            return [self.json(item) for item in value]
        if isinstance(value, dict):
            return {key: self.json(item) for key, item in value.items()}
        return value

    def generated_images(self, images: list[dict] | None) -> list[dict] | None:
        if not images or not self._file_map:
            return images
        return [self._typed_file_id(self.json(image)) for image in images]

    def tool_arguments(
        self, arguments: dict[str, Any], tool_kind: str | None
    ) -> dict[str, Any]:
        if not self._file_map:
            return arguments
        arguments = self.json(arguments)
        field = _reference_image_ids_field()
        if tool_kind == IMAGE_GENERATION_TOOL_ID and isinstance(
            arguments.get(field), list
        ):
            # The image tool strips each id before it loads the file.
            arguments[field] = [
                self._file_map.get(item.strip(), item)
                if isinstance(item, str)
                else item
                for item in arguments[field]
            ]
        field = _file_reader_id_field()
        if tool_kind == FILE_READER_TOOL_ID and isinstance(arguments.get(field), str):
            arguments[field] = self._uuid_file_id(arguments[field])
        return arguments

    def tool_response(self, response: str, tool_kind: str | None) -> str:
        if not self._file_map:
            return response
        if tool_kind == IMAGE_GENERATION_TOOL_ID:
            # `[{"file_id": ..., "revised_prompt": ...}]`
            parsed = _loads_json(response)
            if isinstance(parsed, list):
                remapped = [self._typed_file_id(item) for item in parsed]
                if remapped != parsed:
                    response = json.dumps(remapped)
        elif tool_kind == FILE_READER_TOOL_ID:
            # The saved summary: `{"file_name": ..., "file_id": ..., ...}`
            parsed = _loads_json(response)
            remapped = self._typed_file_id(parsed)
            if remapped != parsed:
                response = json.dumps(remapped)
        return self.text(response) or ""

    def assistant_message(
        self,
        message: AssistantMessage,
        new_id: str,
        call_kinds: dict[str, str | None],
    ) -> AssistantMessage:
        """A saved model generation for the branch: its id, the chat-file URLs
        in its text and the file ids in its tool-call arguments. Thinking is
        kept byte for byte, because providers verify its signature.
        `call_kinds` maps the tool-call ids to the tools that ran them."""
        copy = message.model_copy(deep=True)
        copy.id = new_id
        for block in copy.content:
            if isinstance(block, TextContent):
                block.text = self.text(block.text) or ""
            elif isinstance(block, AgentToolCall):
                block.arguments = self.tool_arguments(
                    block.arguments, call_kinds.get(block.id)
                )
        return copy

    def tool_result(
        self,
        result: StoredToolResult | None,
        tool_kind: str | None,
        message_ids: dict[int, int],
    ) -> StoredToolResult | None:
        """A saved tool result for the branch: its id, and the file ids in its
        text and in the typed details that the UI and the model replay."""
        if result is None:
            return None
        copy = result.model_copy(deep=True)
        copy.id = (
            _fork_runtime_message_id(copy.id, message_ids, self._file_map) or copy.id
        )
        copy.content = self.tool_response(copy.content, tool_kind)
        if isinstance(copy.details, PublishedFiles):
            # The result text of a publish names each file by its id, and
            # since upstream #18676 (`ArtifactPublished`) also by its
            # artifact's id (`library_file_id`, and inside `url`), which the
            # model passes to the library tools.
            for published_file in copy.details.files:
                new_id = self._file_map.get(published_file.file_id)
                if new_id is not None:
                    copy.content = copy.content.replace(published_file.file_id, new_id)
                branch_version = self._published.get(published_file.file_id)
                if branch_version is not None and published_file.artifact_id:
                    copy.content = copy.content.replace(
                        str(published_file.artifact_id), str(branch_version[0])
                    )
        self._typed_details(copy.details)
        return copy

    def _typed_details(self, details: BaseModel | None) -> None:
        """Point the file ids in a result's typed details at the branch's
        copies, in place."""
        if isinstance(details, FinalImageGenerationResponse):
            for image in details.generated_images:
                image.file_id = self.file_id(image.file_id)
                image.url = self.text(image.url) or image.url
        elif isinstance(details, LlmPythonExecutionResult):
            for generated_file in details.generated_files:
                generated_file.file_link = (
                    self.text(generated_file.file_link) or generated_file.file_link
                )
        elif isinstance(details, FileReadResult):
            details.file_id = self._uuid_file_id(details.file_id)
        elif isinstance(details, PublishedFiles):
            # The card of a publish_files call downloads by these ids
            # (upstream #18093), and names the chat artifact and the version
            # that each file is (upstream #18262).
            for published_file in details.files:
                branch_version = self._published.get(published_file.file_id)
                if branch_version is not None:
                    published_file.artifact_id, published_file.version = branch_version
                published_file.file_id = self.file_id(published_file.file_id)
                if published_file.thumbnail_file_id is not None:
                    published_file.thumbnail_file_id = self.file_id(
                        published_file.thumbnail_file_id
                    )
        elif isinstance(details, CodeModeExecutionResult):
            # Code mode saves the calls of a program inside the result of its
            # `execute_code` call, each with the details of an ordinary call.
            for window in details.windows():
                for call in window.calls:
                    call.content = self.text(call.content) or call.content
                    self._typed_details(call.details)

    def _uuid_file_id(self, raw_file_id: str) -> str:
        """File Reader takes each spelling of a UUID that `UUID()` accepts."""
        try:
            return self._file_map.get(str(UUID(raw_file_id)), raw_file_id)
        except ValueError:
            return raw_file_id

    def _typed_file_id(self, item: Any) -> Any:
        if isinstance(item, dict) and isinstance(item.get("file_id"), str):
            return {**item, "file_id": self.file_id(item["file_id"])}
        return item


def _fork_file_copy_id() -> str:
    """The id of the branch's copy of a file. Published files have plain UUID
    ids since upstream #18262 (the chat reaches them through its artifacts,
    not through an id prefix)."""
    return str(uuid4())


def _copy_raw_file(
    file_store: FileStore, old_id: str, new_id: str, new_session_id: UUID
) -> None:
    """Copy a blob (and its plaintext companion, if any) to `new_id`. The caller
    registers `new_id` first so a partial copy is still cleaned up on failure."""
    record = file_store.read_file_record(old_id)
    file_metadata = (
        dict(record.file_metadata) if isinstance(record.file_metadata, dict) else None
    )
    if file_metadata is not None:
        # Incognito teardown deletes every file that carries this key.
        file_metadata.pop(INCOGNITO_SESSION_METADATA_KEY, None)
    if record.file_origin == FileOrigin.CHAT_IMAGE_GEN or (
        record.file_origin in CHAT_ARTIFACT_FILE_ORIGINS
        and CHAT_SESSION_ID_FILE_METADATA_KEY in (file_metadata or {})
    ):
        # Access to a generated image follows its stamped session. The copy
        # belongs to the branch, and a legacy image without a stamp must not
        # produce another file that every user can read. A published file
        # reaches its chat through its artifact (`_copy_fork_artifacts`); only
        # one saved before upstream #18262 carries a stamp, which follows the
        # copy too.
        file_metadata = {
            **(file_metadata or {}),
            **chat_image_gen_metadata(new_session_id),
        }
    with file_store.read_file(old_id, mode="b", use_tempfile=True) as content:
        file_store.save_file(
            content=content,
            display_name=record.display_name,
            file_origin=record.file_origin,
            file_type=record.file_type,
            file_metadata=file_metadata,
            file_id=new_id,
        )

    old_plaintext_id = plaintext_file_name_for_id(old_id)
    if file_store.has_file(old_plaintext_id, FileOrigin.PLAINTEXT_CACHE, "text/plain"):
        with file_store.read_file(
            old_plaintext_id, mode="b", use_tempfile=True
        ) as plaintext:
            file_store.save_file(
                content=plaintext,
                display_name=f"Plaintext for {new_id}",
                file_origin=FileOrigin.PLAINTEXT_CACHE,
                file_type="text/plain",
                file_id=plaintext_file_name_for_id(new_id),
            )


def _delete_copied_files(file_store: FileStore, file_map: dict[str, str]) -> None:
    """Best-effort removal of blob copies after a failed fork. Entries may be
    partial (raw saved, companion not) or not yet written at all."""
    for new_id in file_map.values():
        for file_id in (new_id, plaintext_file_name_for_id(new_id)):
            try:
                file_store.delete_file(file_id, error_on_missing=False)
            except Exception:
                logger.warning("Could not delete fork file copy %s", file_id)


def _tool_kinds(db_session: Session, tool_ids: set[int]) -> dict[int, str | None]:
    """`in_code_tool_id` by tool id. It tells which tool wrote a tool call, and
    so which of its fields hold file ids. Other tools return free text."""
    if not tool_ids:
        return {}
    return dict(
        db_session.execute(
            select(Tool.id, Tool.in_code_tool_id).where(Tool.id.in_(tool_ids))
        )
        .tuples()
        .all()
    )


def _tool_kind_of(tool_kinds: dict[int, str | None], tool_call: ToolCall) -> str | None:
    if tool_call.tool_id is None:
        return None
    return tool_kinds.get(tool_call.tool_id)


def _typed_detail_outputs(details: BaseModel | None) -> list[str]:
    """The ids of the files that a result's typed details say the call wrote.
    A code mode result holds the calls of its program; theirs count too."""
    if isinstance(details, FinalImageGenerationResponse):
        return [image.file_id for image in details.generated_images]
    if isinstance(details, LlmPythonExecutionResult):
        return [
            file_id
            for generated_file in details.generated_files
            if (file_id := _file_id_from_chat_file_url(generated_file.file_link))
        ]
    if isinstance(details, PublishedFiles):
        return [published_file.file_id for published_file in details.files]
    if isinstance(details, CodeModeExecutionResult):
        return [
            file_id
            for window in details.windows()
            for call in window.calls
            for file_id in _typed_detail_outputs(call.details)
        ]
    return []


def _generated_file_refs(
    tool_kind: str | None,
    generated_images: list[dict] | None,
    tool_call_response: str | None,
    tool_call_arguments: dict[str, Any] | None,
    result: StoredToolResult | None = None,
) -> tuple[list[str], list[str]]:
    """The generated-file ids in the typed fields of one tool call, as
    `(outputs, inputs)`. Outputs are the files that the call wrote. Inputs are
    the reference images that the model gave to the image tool. `result` is the
    call's saved result under the shared runtime, whose typed details name the
    files that the result text may not."""
    outputs: list[str] = []
    inputs: list[str] = []

    def add_output(item: Any) -> None:
        file_id = item.get("file_id") if isinstance(item, dict) else None
        if isinstance(file_id, str) and file_id:
            outputs.append(file_id)

    # The column is written only from an image generation result.
    for image in generated_images or []:
        add_output(image)

    outputs.extend(
        _typed_detail_outputs(result.details if result is not None else None)
    )

    if tool_kind == IMAGE_GENERATION_TOOL_ID:
        # Rows from before the `generated_images` column: ids in the response.
        response = _loads_json(tool_call_response)
        for item in response if isinstance(response, list) else []:
            add_output(item)
        references = (tool_call_arguments or {}).get(_reference_image_ids_field())
        inputs.extend(
            # The image tool strips each id before it loads the file.
            item.strip()
            for item in (references if isinstance(references, list) else [])
            if isinstance(item, str) and item.strip()
        )
    elif tool_kind == PYTHON_TOOL_ID:
        response = _loads_json(tool_call_response)
        generated_files = (
            response.get("generated_files") if isinstance(response, dict) else None
        )
        for generated_file in (
            generated_files if isinstance(generated_files, list) else []
        ):
            file_link = (
                generated_file.get("file_link")
                if isinstance(generated_file, dict)
                else None
            )
            file_id = (
                _file_id_from_chat_file_url(file_link)
                if isinstance(file_link, str)
                else None
            )
            if file_id:
                outputs.append(file_id)
    return outputs, inputs


def _fork_lineage(db_session: Session, user: User, source: ChatSession) -> set[UUID]:
    """The source and the chats it was branched from, while `user` owns them.
    A branch made before the fork copied generated files still points at the
    files of its origin."""
    lineage = {source.id}
    current = source
    while current.forked_from_chat_session_id is not None:
        origin = db_session.get(ChatSession, current.forked_from_chat_session_id)
        if origin is None or origin.user_id != user.id or origin.id in lineage:
            break
        lineage.add(origin.id)
        current = origin
    return lineage


def _generated_files_to_copy(
    db_session: Session,
    user: User,
    source: ChatSession,
    outputs: list[str],
    inputs: list[str],
) -> list[str]:
    """The chat output files (generated images and published files) that
    the branch gets its own copy of.

    A reader of a shared branch can read each copy, so a copy must be a file of
    the source chat:

    - an output stamped with the source, or with a chat in its lineage;
    - a generated image without a stamp that is an output (legacy row, every
      user can read it already);
    - an input stamped with the source.

    A published file belongs to the chat of its artifact (upstream #18262),
    which stands in for the stamp. One without an artifact and without a stamp
    is read by nobody, so it gets no copy. A thumbnail is never a candidate:
    it is copied with the version that links it (`_copy_fork_artifacts`).

    Any other reference stays as it is. That includes a file from another chat
    of the same user, which the source only names.
    """
    candidates = list(dict.fromkeys([*outputs, *inputs]))
    if not candidates:
        return []
    records = {
        record.file_id: record
        for record in db_session.scalars(
            select(FileRecord).where(FileRecord.file_id.in_(candidates))
        ).all()
    }
    lineage = _fork_lineage(db_session, user, source)
    output_ids = set(outputs)
    artifact_chats = {
        version.file_id: artifact.chat_session_id
        for version, artifact in _artifact_versions_of_files(db_session, candidates)
    }

    to_copy: list[str] = []
    for file_id in candidates:
        record = records.get(file_id)
        if (
            record is None
            or record.file_origin not in CHAT_OUTPUT_FILE_ORIGINS
            or record.file_origin == FileOrigin.CHAT_ARTIFACT_THUMBNAIL
        ):
            continue
        metadata = (
            record.file_metadata if isinstance(record.file_metadata, dict) else {}
        )
        if INCOGNITO_SESSION_METADATA_KEY in metadata:
            continue
        artifact_chat = artifact_chats.get(file_id)
        if artifact_chat is not None:
            if artifact_chat == source.id or (
                file_id in output_ids and artifact_chat in lineage
            ):
                to_copy.append(file_id)
            continue
        stamp = metadata.get(CHAT_SESSION_ID_FILE_METADATA_KEY)
        if stamp is None:
            if (
                file_id in output_ids
                and record.file_origin == FileOrigin.CHAT_IMAGE_GEN
            ):
                to_copy.append(file_id)
            continue
        try:
            stamped_session_id = UUID(str(stamp))
        except ValueError:
            continue
        if stamped_session_id == source.id or (
            file_id in output_ids and stamped_session_id in lineage
        ):
            to_copy.append(file_id)
    return to_copy


def _artifact_versions_of_files(
    db_session: Session, file_ids: list[str]
) -> list[tuple[ChatArtifactVersion, ChatArtifact]]:
    """The chat artifact versions (upstream #18262) whose published file is
    one of `file_ids`, each with its artifact, by the artifact's first publish
    and then by version. A file that is no version of an artifact (any other
    file, or one published before the artifact tables) has no entry."""
    if not file_ids:
        return []
    versions = db_session.scalars(
        select(ChatArtifactVersion).where(ChatArtifactVersion.file_id.in_(file_ids))
    ).all()
    if not versions:
        return []
    artifacts = {
        artifact.id: artifact
        for artifact in db_session.scalars(
            select(ChatArtifact).where(
                ChatArtifact.id.in_({version.artifact_id for version in versions})
            )
        ).all()
    }
    pairs = [
        (version, artifacts[version.artifact_id])
        for version in versions
        if version.artifact_id in artifacts
    ]
    return sorted(
        pairs,
        key=lambda pair: (
            # `created_at` has a server default; a row not yet flushed has none.
            pair[1].created_at or datetime.min.replace(tzinfo=timezone.utc),
            str(pair[1].id),
            pair[0].version,
        ),
    )


def _copy_fork_artifacts(
    db_session: Session,
    file_store: FileStore,
    user: User,
    new_session_id: UUID,
    file_map: dict[str, str],
    published: dict[str, tuple[UUID, int]],
) -> None:
    """Give the branch its own chat artifacts (upstream #18262) for the
    published files that it got copies of, and fill `published`.

    A published file reaches its chat through `chat_artifact_version` ->
    `chat_artifact`: read access, the chat's file list, `artifacts_list` and
    the hard chat delete all go that way. So each copied file becomes a
    version of an artifact of the branch, at the same path and with the same
    version number, and a thumbnail gets its own copy. Without these rows the
    branch's copy would be read only through a saved message that lists it and
    would be missing from the branch's file list; with the source's rows the
    two chats would share one blob, which a hard delete of either removes.

    Only the versions that the copied path names are copied, so the branch's
    list holds what its history published. Flushes only."""
    if not file_map:
        return
    rows = _artifact_versions_of_files(db_session, list(file_map))
    # One artifact per path in the branch: two chats of a lineage can each
    # hold an artifact at one path.
    branch_artifacts: dict[str, ChatArtifact] = {}
    used_versions: dict[UUID, set[int]] = {}
    for source_version, source_artifact in rows:
        artifact = branch_artifacts.get(source_artifact.path)
        if artifact is None:
            artifact = ChatArtifact(
                id=uuid4(),
                chat_session_id=new_session_id,
                user_id=user.id,
                path=source_artifact.path,
                # A rename's name (upstream #18435) stays with the copy.
                name=source_artifact.name,
                created_at=source_artifact.created_at,
                updated_at=source_artifact.updated_at,
                # The branch's artifact is a search document of its own
                # (upstream #18429): the indexing beat picks up PENDING rows.
                **_INDEX_PENDING,
            )
            db_session.add(artifact)
            db_session.flush()
            branch_artifacts[source_artifact.path] = artifact
        elif (
            source_artifact.updated_at is not None
            and artifact.updated_at is not None
            and source_artifact.updated_at > artifact.updated_at
        ):
            artifact.updated_at = source_artifact.updated_at
        taken = used_versions.setdefault(artifact.id, set())
        version = source_version.version
        while version in taken:
            version += 1
        taken.add(version)

        thumbnail_copy: str | None = None
        old_thumbnail = source_version.thumbnail_file_id
        if old_thumbnail is not None:
            if old_thumbnail not in file_map:
                # Register before writing so a failed copy is still cleaned up.
                file_map[old_thumbnail] = _fork_file_copy_id()
                try:
                    _copy_raw_file(
                        file_store,
                        old_thumbnail,
                        file_map[old_thumbnail],
                        new_session_id,
                    )
                except Exception:
                    # A version is valid without its thumbnail (upstream keeps
                    # a publish whose render failed), so the branch is too.
                    logger.warning(
                        "Could not copy thumbnail %s into a branch",
                        old_thumbnail,
                        exc_info=True,
                    )
                    _delete_copied_files(
                        file_store, {old_thumbnail: file_map.pop(old_thumbnail)}
                    )
            thumbnail_copy = file_map.get(old_thumbnail)

        db_session.add(
            ChatArtifactVersion(
                artifact_id=artifact.id,
                version=version,
                file_id=file_map[source_version.file_id],
                title=source_version.title,
                version_reason=source_version.version_reason,
                thumbnail_file_id=thumbnail_copy,
                # `preview_file_id` (the PDF of a PowerPoint or Word file,
                # upstream #18567) is unique per version and is not copied:
                # the branch's first preview request renders its own.
                created_at=source_version.created_at,
            )
        )
        published[source_version.file_id] = (artifact.id, version)
    db_session.flush()


def _copy_fork_files(
    db_session: Session,
    file_store: FileStore,
    user: User,
    source: ChatSession,
    path: list[ChatMessage],
    child_runs: list["_ForkChildRun"],
    tool_calls: list[ToolCall],
    tool_kinds: dict[int, str | None],
    prefill_text: str | None,
    new_session_id: UUID,
    file_map: dict[str, str],
    published: dict[str, tuple[UUID, int]],
) -> dict[int, list[FileDescriptor] | None]:
    """First pass of a fork: copy every file of the copied path, once per fork,
    and fill `file_map`. Returns the branch descriptors by source message id.

    The pass is complete before a row is written, because a reference to a
    file can come before the message that holds the file."""
    outputs: list[str] = []
    # Every text that is copied: the messages of the path and of the child
    # runs under it, and the text of each saved model generation.
    copied_messages = [
        *path,
        *(message for run in child_runs for message in (run.question, run.response)),
    ]
    texts = [message.message for message in copied_messages]
    texts.extend(
        block.text
        for message in copied_messages
        for item in message.response_items
        for block in item.message.content
        if isinstance(block, TextContent)
    )
    # A link in a message, or in the prefill, can name a generated file of a
    # sibling response, which is not on the copied path. It is an input: the
    # branch gets a copy only if the file carries the stamp of the source.
    inputs: list[str] = [
        file_id
        for text in (*texts, prefill_text)
        for file_id in _chat_file_ids_in_text(text)
    ]
    for tool_call in tool_calls:
        call_outputs, call_inputs = _generated_file_refs(
            tool_kind=_tool_kind_of(tool_kinds, tool_call),
            generated_images=tool_call.generated_images,
            tool_call_response=tool_call.tool_call_response,
            tool_call_arguments=tool_call.tool_call_arguments,
            result=tool_call.result,
        )
        outputs.extend(call_outputs)
        inputs.extend(call_inputs)

    for old_id in _generated_files_to_copy(db_session, user, source, outputs, inputs):
        if old_id not in file_map:
            # Register before writing so a failed copy is still cleaned up.
            file_map[old_id] = _fork_file_copy_id()
            _copy_raw_file(file_store, old_id, file_map[old_id], new_session_id)

    descriptors = {
        message.id: _copied_descriptors(
            message.files, file_map, file_store, new_session_id
        )
        for message in path
    }
    # After the descriptors: a saved response lists the files it published,
    # so every copy of a published file exists by now.
    _copy_fork_artifacts(
        db_session, file_store, user, new_session_id, file_map, published
    )
    return descriptors


def _copied_descriptors(
    files: list[FileDescriptor] | None,
    file_map: dict[str, str],
    file_store: FileStore,
    new_session_id: UUID,
) -> list[FileDescriptor] | None:
    """Descriptors for the fork. UserFile-backed files stay shared; raw blobs
    are copied once per fork and re-pointed at the copy."""
    out: list[FileDescriptor] = []
    for descriptor in files or []:
        if descriptor.get("user_file_id"):
            out.append(descriptor)
            continue
        old_id = descriptor["id"]
        if old_id not in file_map:
            # Register before writing so a failed copy is still cleaned up.
            file_map[old_id] = _fork_file_copy_id()
            _copy_raw_file(file_store, old_id, file_map[old_id], new_session_id)
        out.append({**descriptor, "id": file_map[old_id]})
    return out or None


def _clone_search_doc(
    db_session: Session, doc: DBSearchDoc, doc_map: dict[int, int]
) -> int:
    if doc.id in doc_map:
        return doc_map[doc.id]
    new_doc = create_search_doc_from_saved_search_doc(
        translate_db_search_doc_to_saved_search_doc(doc)
    )
    db_session.add(new_doc)
    db_session.flush()
    doc_map[doc.id] = new_doc.id
    return new_doc.id


def _clone_tool_call(
    db_session: Session,
    tool_call: ToolCall,
    new_session_id: UUID,
    new_message_id: int | None,
    new_parent_tool_call_id: int | None,
    children_by_parent: dict[int, list[ToolCall]],
    doc_map: dict[int, int],
    remap: _ForkFileRemap,
    tool_kinds: dict[int, str | None],
    message_ids: dict[int, int],
    tool_call_ids: dict[int, int],
) -> list[int]:
    """Clone one tool call and its descendants. Returns every cloned search doc
    id linked under it so the caller can also link them to the message.

    `message_ids` maps the chat messages copied so far (source id to branch
    id); `tool_call_ids` is filled with the same map for tool calls."""
    tool_kind = _tool_kind_of(tool_kinds, tool_call)
    new_tool_call = ToolCall(
        chat_session_id=new_session_id,
        parent_chat_message_id=new_message_id,
        parent_tool_call_id=new_parent_tool_call_id,
        turn_number=tool_call.turn_number,
        tab_index=tool_call.tab_index,
        tool_id=tool_call.tool_id,
        # The name the call's card shows on a reload (upstream #17663).
        display_name=tool_call.display_name,
        tool_call_id=tool_call.tool_call_id,
        reasoning_tokens=remap.text(tool_call.reasoning_tokens),
        tool_call_arguments=remap.tool_arguments(
            tool_call.tool_call_arguments, tool_kind
        ),
        # A call saved before the shared runtime keeps its output here, and
        # replay reads generated-file ids out of it.
        legacy_response=remap.tool_response(tool_call.legacy_response, tool_kind),
        # The shared runtime's record of the call: without it the branch
        # would show the call with no result and the model would see none.
        operation_status=_fork_execution_status(tool_call.operation_status),
        result=remap.tool_result(tool_call.result, tool_kind, message_ids),
        tool_call_tokens=tool_call.tool_call_tokens,
        # Points at the branch's copies: both `file_id` and `url` carry the id.
        generated_images=remap.generated_images(tool_call.generated_images),
    )
    db_session.add(new_tool_call)
    db_session.flush()
    tool_call_ids[tool_call.id] = new_tool_call.id

    doc_ids = [
        _clone_search_doc(db_session, doc, doc_map) for doc in tool_call.search_docs
    ]
    add_search_docs_to_tool_call(
        tool_call_id=new_tool_call.id, search_doc_ids=doc_ids, db_session=db_session
    )

    for child in sorted(
        children_by_parent.get(tool_call.id, []),
        key=lambda tc: (tc.turn_number, tc.tab_index),
    ):
        doc_ids.extend(
            _clone_tool_call(
                db_session=db_session,
                tool_call=child,
                new_session_id=new_session_id,
                new_message_id=None,
                new_parent_tool_call_id=new_tool_call.id,
                children_by_parent=children_by_parent,
                doc_map=doc_map,
                remap=remap,
                tool_kinds=tool_kinds,
                message_ids=message_ids,
                tool_call_ids=tool_call_ids,
            )
        )
    return doc_ids


def _fork_accepted_inputs(
    inputs: list[AcceptedChatInput] | None,
    remap: "_ForkFileRemap",
    message_ids: dict[int, int],
) -> list[AcceptedChatInput]:
    """The messages a model generation accepted, as its copy in a branch keeps
    them. An input's own id is not a chat message id and stays. The run that
    sent an agent result is named by its response's message id, which is
    mapped when that response is already copied (see `_copy_fork_path` for the
    runs that are copied later)."""
    return [
        accepted.model_copy(
            update={
                "content": remap.text(accepted.content) or "",
                "source_run_id": _fork_runtime_message_id(
                    accepted.source_run_id, message_ids
                )
                or accepted.source_run_id,
            }
        )
        for accepted in inputs or []
    ]


def _clone_response_record(
    db_session: Session,
    src: ChatMessage,
    new_message: ChatMessage,
    children_by_parent: dict[int, list[ToolCall]],
    doc_map: dict[int, int],
    remap: _ForkFileRemap,
    tool_kinds: dict[int, str | None],
    message_ids: dict[int, int],
    tool_call_ids: dict[int, int],
) -> list[int]:
    """Copy what the shared runtime saved for response `src` onto its copy
    `new_message`: the outcome, each model generation (`chat_response_item`)
    and each tool call with its result. A response saved before the shared
    runtime has only tool calls. Returns the cloned search doc ids.

    The UI replays a reopened chat from these rows, and the next message's
    prompt is built from them, so a branch without them would show an answer
    with no tool results and could not be continued faithfully."""
    new_message.response_status, new_message.response_failure = _fork_response_outcome(
        src
    )
    tool_calls = sorted(
        src.tool_calls or [], key=lambda tc: (tc.turn_number, tc.tab_index)
    )
    # The saved generation names its calls by id; the tool that ran each one
    # is on the tool call row of the same step.
    call_kinds: dict[int, dict[str, str | None]] = {}
    for tool_call in tool_calls:
        call_kinds.setdefault(tool_call.turn_number, {})[tool_call.tool_call_id] = (
            _tool_kind_of(tool_kinds, tool_call)
        )
    for item in sorted(src.response_items, key=lambda item: item.step_index):
        # Item ids are primary keys and embed the response's message id.
        new_item_id = (
            _fork_runtime_message_id(item.id, {src.id: new_message.id})
            or f"{new_message.id}:{item.step_index}"
        )
        db_session.add(
            ChatResponseItem(
                id=new_item_id,
                chat_message_id=new_message.id,
                step_index=item.step_index,
                message=remap.assistant_message(
                    item.message, new_item_id, call_kinds.get(item.step_index, {})
                ),
                # A message that was sent into the running response is saved
                # only here (upstream #17678), so the branch needs it both to
                # show it and to rebuild the model's history.
                inputs=_fork_accepted_inputs(item.inputs, remap, message_ids),
                generation_status=_fork_execution_status(item.generation_status),
                is_answer=item.is_answer,
                # Sources are named by document id, which a copy keeps.
                rendering=item.rendering,
            )
        )
    doc_ids: list[int] = []
    for tool_call in tool_calls:
        doc_ids.extend(
            _clone_tool_call(
                db_session=db_session,
                tool_call=tool_call,
                new_session_id=new_message.chat_session_id,
                new_message_id=new_message.id,
                # A child run's tool calls also point at the call that started
                # the run, which was copied before them.
                new_parent_tool_call_id=(
                    tool_call_ids.get(tool_call.parent_tool_call_id)
                    if tool_call.parent_tool_call_id is not None
                    else None
                ),
                children_by_parent=children_by_parent,
                doc_map=doc_map,
                remap=remap,
                tool_kinds=tool_kinds,
                message_ids=message_ids,
                tool_call_ids=tool_call_ids,
            )
        )
    db_session.flush()
    return doc_ids


@dataclass(frozen=True)
class _ForkChildRun:
    """One run of a child agent (deep research, coding): the instruction and
    the response, both rows of the child's own chat session."""

    question: ChatMessage
    response: ChatMessage


def _load_fork_child_runs(
    db_session: Session, path: list[ChatMessage]
) -> list[_ForkChildRun]:
    """The child-agent runs that the tool calls of `path` started, parents
    before children and, per level, oldest first (so a run comes after the run
    of the same agent that it continues)."""
    runs: list[_ForkChildRun] = []
    seen: set[int] = set()
    invoking_ids = [tool_call.id for src in path for tool_call in src.tool_calls or []]
    for _depth in range(MAX_AGENT_DEPTH + 1):
        if not invoking_ids:
            break
        questions = {
            question.id: question
            for question in db_session.scalars(
                select(ChatMessage).where(
                    ChatMessage.invoking_tool_call_id.in_(invoking_ids)
                )
            ).all()
        }
        if not questions:
            break
        responses = db_session.scalars(
            select(ChatMessage)
            .where(
                ChatMessage.parent_message_id.in_(list(questions)),
                ChatMessage.message_type == MessageType.ASSISTANT,
            )
            .options(
                selectinload(ChatMessage.response_items),
                selectinload(ChatMessage.tool_calls).selectinload(ToolCall.search_docs),
            )
        ).all()
        invoking_ids = []
        for response in sorted(responses, key=lambda response: response.id):
            question = (
                questions.get(response.parent_message_id)
                if response.parent_message_id is not None
                else None
            )
            if question is None or response.id in seen:
                continue
            if len(runs) >= MAX_AGENT_HISTORY_RUNS:
                raise OnyxError(
                    OnyxErrorCode.BAD_REQUEST,
                    "This chat has too many agent runs to branch",
                )
            seen.add(response.id)
            runs.append(_ForkChildRun(question=question, response=response))
            invoking_ids.extend(tool_call.id for tool_call in response.tool_calls or [])
    return runs


def _copy_fork_child_runs(
    db_session: Session,
    user: User,
    new_persona_id: int | None,
    child_runs: list[_ForkChildRun],
    doc_map: dict[int, int],
    remap: _ForkFileRemap,
    tool_kinds: dict[int, str | None],
    message_ids: dict[int, int],
    tool_call_ids: dict[int, int],
) -> list[int]:
    """Copy the child-agent runs under the copied path. Each child agent is a
    chat session of its own (`spawned_by_message_id`), so the branch gets its
    own child sessions, linked to the branch's tool calls. Returns the cloned
    search doc ids, which the caller links to the branch as the source's are.

    A run is skipped when its invoking tool call, the response that created
    its agent, or the run it continues is not copied. The copied part of an
    agent's history is then still one chain, as the runtime requires."""
    new_sessions: dict[UUID, ChatSession] = {}
    doc_ids: list[int] = []
    for run in child_runs:
        question, response = run.question, run.response
        old_session = db_session.get(ChatSession, question.chat_session_id)
        if (
            old_session is None
            or old_session.spawned_by_message_id is None
            or question.invoking_tool_call_id is None
        ):
            continue
        new_creator_id = message_ids.get(old_session.spawned_by_message_id)
        new_invoking_id = tool_call_ids.get(question.invoking_tool_call_id)
        new_predecessor_id: int | None = None
        if question.parent_message_id is not None:
            new_predecessor_id = message_ids.get(question.parent_message_id)
            if new_predecessor_id is None:
                continue
        if new_creator_id is None or new_invoking_id is None:
            continue

        new_session = new_sessions.get(old_session.id)
        if new_session is None:
            new_session = ChatSession(
                spawned_by_message_id=new_creator_id,
                user_id=user.id,
                persona_id=new_persona_id,
                onyxbot_flow=False,
                incognito_record_mode=None,
                agent_name=old_session.agent_name,
                description=old_session.description,
                restoration_config=old_session.restoration_config,
            )
            db_session.add(new_session)
            db_session.flush()
            new_sessions[old_session.id] = new_session

        new_question = ChatMessage(
            chat_session_id=new_session.id,
            parent_message_id=new_predecessor_id,
            invoking_tool_call_id=new_invoking_id,
            message=remap.text(question.message) or "",
            token_count=question.token_count,
            message_type=MessageType.USER,
            time_sent=question.time_sent,
        )
        db_session.add(new_question)
        db_session.flush()
        new_response = ChatMessage(
            chat_session_id=new_session.id,
            parent_message_id=new_question.id,
            message=remap.text(response.message) or "",
            token_count=response.token_count,
            message_type=MessageType.ASSISTANT,
            error=response.error,
            time_sent=response.time_sent,
            model_display_name=response.model_display_name,
            request_params=response.request_params,
        )
        db_session.add(new_response)
        db_session.flush()
        new_question.latest_child_message_id = new_response.id
        message_ids[question.id] = new_question.id
        message_ids[response.id] = new_response.id
        doc_ids.extend(
            _clone_response_record(
                db_session=db_session,
                src=response,
                new_message=new_response,
                children_by_parent={},
                doc_map=doc_map,
                remap=remap,
                tool_kinds=tool_kinds,
                message_ids=message_ids,
                tool_call_ids=tool_call_ids,
            )
        )
    return doc_ids


def _fork_path(
    messages_by_id: dict[int, ChatMessage], fork_point: ChatMessage
) -> list[ChatMessage]:
    """Walk parent pointers from the fork point to the root. Returns the path
    in chronological order without the root SYSTEM row."""
    path: list[ChatMessage] = []
    seen: set[int] = set()
    current = fork_point
    while current.parent_message_id is not None:
        seen.add(current.id)
        path.append(current)
        parent = messages_by_id.get(current.parent_message_id)
        if parent is None or parent.id in seen:
            raise OnyxError(
                OnyxErrorCode.INTERNAL_ERROR,
                f"Broken message chain above message {current.id}",
            )
        current = parent
    if current.message_type != MessageType.SYSTEM:
        raise OnyxError(
            OnyxErrorCode.INTERNAL_ERROR,
            f"Message chain does not end at a system root ({current.id})",
        )
    path.reverse()
    for previous, message in zip(path, path[1:], strict=False):
        if (
            previous.message_type == MessageType.ASSISTANT
            and message.message_type == MessageType.ASSISTANT
        ):
            raise OnyxError(
                OnyxErrorCode.BAD_REQUEST,
                "Invalid message chain, cannot have two assistant messages in a row",
            )
    return path


def get_owned_chat_session_for_fork(
    db_session: Session, user: User, chat_session_id: UUID
) -> ChatSession:
    """The source of a fork: must exist, be live, and belong to `user`.
    Non-owners get the same 404 as a missing session."""
    source = db_session.get(ChatSession, chat_session_id)
    if source is None or source.deleted or source.user_id != user.id:
        raise OnyxError(OnyxErrorCode.NOT_FOUND, "Chat session not found")
    if source.incognito_record_mode is not None:
        raise OnyxError(OnyxErrorCode.BAD_REQUEST, "Incognito chats cannot be branched")
    return source


def fork_chat_session(
    db_session: Session,
    user: User,
    source: ChatSession,
    fork_at_message_id: int,
) -> ForkResult:
    """Copy the active path up to `fork_at_message_id` into a new session.

    `source` comes from `get_owned_chat_session_for_fork`. Branching at a USER
    message copies the history before it and returns the message for the
    client to prefill. All session rows are one transaction. Blob copies (and
    their file records) are written by the file store as they go and are
    deleted best-effort if the fork fails.
    """
    messages_by_id = {
        message.id: message
        for message in db_session.scalars(
            select(ChatMessage).where(ChatMessage.chat_session_id == source.id)
        ).all()
    }
    fork_point = messages_by_id.get(fork_at_message_id)
    if (
        fork_point is None
        or fork_point.message_type not in (MessageType.USER, MessageType.ASSISTANT)
        or fork_point.last_summarized_message_id is not None
    ):
        raise OnyxError(
            OnyxErrorCode.BAD_REQUEST, "Message cannot be used as a branch point"
        )

    path = _fork_path(messages_by_id, fork_point)
    prefill_source: ChatMessage | None = None
    if fork_point.message_type == MessageType.USER:
        prefill_source = path.pop()
    path_ids = {message.id for message in path}

    if path_ids:
        # Populates the relationships on the already-loaded instances.
        db_session.scalars(
            select(ChatMessage)
            .where(ChatMessage.id.in_(path_ids))
            .options(
                selectinload(ChatMessage.search_docs),
                selectinload(ChatMessage.response_items),
                selectinload(ChatMessage.tool_calls).selectinload(ToolCall.search_docs),
            )
        ).unique().all()
    children_by_parent: dict[int, list[ToolCall]] = {}
    for nested in db_session.scalars(
        select(ToolCall)
        .where(
            ToolCall.chat_session_id == source.id,
            ToolCall.parent_tool_call_id.isnot(None),
        )
        .options(selectinload(ToolCall.search_docs))
    ).all():
        if nested.parent_tool_call_id is not None:
            children_by_parent.setdefault(nested.parent_tool_call_id, []).append(nested)

    # The child-agent runs (deep research, coding) that the path started.
    child_runs = _load_fork_child_runs(db_session, path)

    # A context summary is a SUMMARY row whose cutoff names a runtime message.
    # It is carried only when its parent is copied and its cutoff names a
    # copied message (checked once the copies have ids, in `_copy_fork_path`).
    summary = find_summary_for_branch(db_session, path) if path else None
    if summary is not None and (
        summary.parent_message_id not in path_ids
        or summary.last_summarized_message_id is None
    ):
        summary = None

    persona_id = DEFAULT_PERSONA_ID
    if source.persona_id is not None and user_can_access_persona(
        db_session, source.persona_id, user, get_editable=False
    ):
        persona_id = source.persona_id

    # The saved tool options and search filters (upstream #17675, renamed in
    # #17794): the composer shows them and every turn that the server starts
    # uses them, so a branch of a restricted chat must start with the same
    # restrictions. Tools, plugins and the preferred tool belong to the
    # source's agent; when the branch falls back to the default agent it
    # keeps only the search filters.
    tool_options = source.tool_options
    if (
        tool_options is not None
        and source.persona_id is not None
        and persona_id != source.persona_id
    ):
        tool_options = ToolOptions(
            internal_search_filters=tool_options.internal_search_filters
        )

    # Not copied, on purpose: the source's pending input (`chat_input`: queued
    # or interrupting messages and agent results), `queue_paused_at`, and
    # approval requests. A queued message is work the user queued for the
    # source chat; copied, it would start a turn in the branch that nobody
    # asked for there. An approval request belongs to a suspended response,
    # which is a failed response in the branch (`_fork_response_outcome`).
    new_session = ChatSession(
        user_id=user.id,
        persona_id=persona_id,
        tool_options=tool_options,
        description=_fork_title(source.description),
        llm_override=source.llm_override,
        prompt_override=source.prompt_override,
        project_id=source.project_id,
        temperature_override=source.temperature_override,
        reasoning_effort_override=source.reasoning_effort_override,
        current_alternate_model=source.current_alternate_model,
        onyxbot_flow=False,
        slack_thread_id=None,
        incognito_record_mode=None,
        forked_from_chat_session_id=source.id,
    )
    db_session.add(new_session)
    db_session.flush()

    root = ChatMessage(
        chat_session_id=new_session.id,
        parent_message_id=None,
        latest_child_message_id=None,
        message="",
        token_count=0,
        message_type=MessageType.SYSTEM,
    )
    db_session.add(root)
    db_session.flush()

    file_store = get_default_file_store()
    file_map: dict[str, str] = {}
    try:
        _copy_fork_path(
            db_session=db_session,
            file_store=file_store,
            file_map=file_map,
            user=user,
            source=source,
            path=path,
            child_runs=child_runs,
            summary=summary,
            prefill_text=prefill_source.message if prefill_source else None,
            new_session=new_session,
            root=root,
            children_by_parent=children_by_parent,
        )
        db_session.commit()
    except Exception:
        db_session.rollback()
        _delete_copied_files(file_store, file_map)
        raise

    prefill_message: str | None = None
    prefill_files: list[FileDescriptor] = []
    prefill_skipped_file_count = 0
    if prefill_source is not None:
        # The client sends this text into the branch, so its links must point
        # at the branch's copies too.
        prefill_message = _ForkFileRemap(file_map).text(prefill_source.message)
        # Only UserFile-backed attachments can be re-attached by the client.
        # A raw copy would have no message to hang its access check on.
        source_files = prefill_source.files or []
        prefill_files = [fd for fd in source_files if fd.get("user_file_id")]
        prefill_skipped_file_count = len(source_files) - len(prefill_files)

    return ForkResult(
        chat_session=new_session,
        prefill_message=prefill_message,
        prefill_files=prefill_files,
        prefill_skipped_file_count=prefill_skipped_file_count,
    )


def _copy_fork_question_requests(
    db_session: Session, new_session_id: UUID, message_ids: dict[int, int]
) -> None:
    """Copy the questions that the copied responses' agents asked the user,
    with their answers (upstream #18008, `question_request`). A saved response
    shows each one as a card at the call that asked; without the row the
    branch would show neither the question nor what the user answered.

    A question that still waits is not copied: its response is suspended, and
    a suspended response is a failed one in the branch
    (`_fork_response_outcome`). A copied waiting row would also block every
    send in the branch, because nothing there could answer it."""
    if not message_ids:
        return
    questions = db_session.scalars(
        select(QuestionRequest)
        .where(QuestionRequest.chat_message_id.in_(list(message_ids)))
        .order_by(QuestionRequest.created_at, QuestionRequest.id)
    ).all()
    for question in questions:
        if question.outcome is None:
            continue
        db_session.add(
            QuestionRequest(
                id=uuid4(),
                chat_session_id=new_session_id,
                chat_message_id=message_ids[question.chat_message_id],
                # The model's id of the call that asked; `_clone_tool_call`
                # and the saved generations keep it.
                tool_call_id=question.tool_call_id,
                questions=question.questions,
                answers=question.answers,
                message=question.message,
                outcome=question.outcome,
                answered_via=question.answered_via,
                created_at=question.created_at,
                resolved_at=question.resolved_at,
            )
        )


def _copy_fork_path(
    db_session: Session,
    file_store: FileStore,
    file_map: dict[str, str],
    user: User,
    source: ChatSession,
    path: list[ChatMessage],
    child_runs: list[_ForkChildRun],
    summary: ChatMessage | None,
    prefill_text: str | None,
    new_session: ChatSession,
    root: ChatMessage,
    children_by_parent: dict[int, list[ToolCall]],
) -> None:
    """Copy the path into the new session: the messages with their docs,
    files and tool calls, what the shared runtime saved for each response
    (outcome, model generations, tool results), the child-agent runs under
    them, and the summary. Flushes only; the caller commits. `prefill_text` is
    the message that the client will send into the branch; its links get
    copies.

    The questions that a response's agent asked the user are copied with
    their answers (`_copy_fork_question_requests`).

    Not copied, on purpose: `chat_response_checkpoint` rows. A checkpoint is
    the paused execution state of one response, bound to that response's id
    and to a digest of its history, and only its owning run can resume it. A
    response that was paused or running in the source becomes a failed
    response in the branch (`_fork_response_outcome`). Context summaries of a
    child agent are not copied either: the runtime ignores a missing summary
    and compacts the agent's history again when it is next used."""
    new_session_id = new_session.id
    # Source file id of a copied published file -> the branch's artifact and
    # version (`_copy_fork_artifacts`).
    published: dict[str, tuple[UUID, int]] = {}
    path_tool_calls: list[ToolCall] = []
    pending = [
        tool_call
        for src in (*path, *(run.response for run in child_runs))
        for tool_call in src.tool_calls or []
    ]
    while pending:
        tool_call = pending.pop()
        path_tool_calls.append(tool_call)
        pending.extend(children_by_parent.get(tool_call.id, []))
    # `tool_id` is nullable upstream (#16712); a call without one has no kind.
    tool_kinds = _tool_kinds(
        db_session,
        {tc.tool_id for tc in path_tool_calls if tc.tool_id is not None},
    )

    # Copy every file first: text anywhere on the path may link to it.
    copied_files_by_message = _copy_fork_files(
        db_session=db_session,
        file_store=file_store,
        user=user,
        source=source,
        path=path,
        child_runs=child_runs,
        tool_calls=path_tool_calls,
        tool_kinds=tool_kinds,
        prefill_text=prefill_text,
        new_session_id=new_session_id,
        file_map=file_map,
        published=published,
    )
    remap = _ForkFileRemap(file_map, published)

    doc_map: dict[int, int] = {}
    msg_map: dict[int, ChatMessage] = {}
    # Source id to branch id, for chat messages and for tool calls. Runtime
    # ids embed message ids; child runs hang off tool calls.
    message_ids: dict[int, int] = {}
    tool_call_ids: dict[int, int] = {}
    previous_new = root
    for src in path:
        new_msg = create_new_chat_message(
            chat_session_id=new_session_id,
            parent_message=previous_new,
            message=remap.text(src.message) or "",
            token_count=src.token_count,
            message_type=src.message_type,
            files=copied_files_by_message[src.id],
            # What the question tagged with `@` and the `<skill>` message each
            # pick gave the model (upstream #17817/#17818); both are part of
            # the conversation that the next turn's history is built from.
            # `skill_messages` is a deferred column, read only for a message
            # that picked something (as `load_message_branch` does).
            mentions=list(src.mentions or []),
            skill_messages=list(src.skill_messages or []) if src.mentions else [],
            error=src.error,
            reasoning_tokens=remap.text(src.reasoning_tokens),
            db_session=db_session,
            commit=False,
        )
        new_msg.time_sent = src.time_sent
        new_msg.is_clarification = src.is_clarification
        new_msg.processing_duration_seconds = src.processing_duration_seconds
        new_msg.model_display_name = src.model_display_name
        new_msg.request_params = src.request_params

        message_doc_ids = [
            _clone_search_doc(db_session, doc, doc_map) for doc in src.search_docs
        ]
        if src.citations:
            new_msg.citations = {
                num: doc_map[old_id]
                for num, old_id in src.citations.items()
                if old_id in doc_map
            }
        message_ids[src.id] = new_msg.id
        message_doc_ids.extend(
            _clone_response_record(
                db_session=db_session,
                src=src,
                new_message=new_msg,
                children_by_parent=children_by_parent,
                doc_map=doc_map,
                remap=remap,
                tool_kinds=tool_kinds,
                message_ids=message_ids,
                tool_call_ids=tool_call_ids,
            )
        )
        # Tool-call docs are also linked to the message: orphan cleanup only
        # looks at chat_message__search_doc.
        add_search_docs_to_chat_message(
            chat_message_id=new_msg.id,
            search_doc_ids=list(dict.fromkeys(message_doc_ids)),
            db_session=db_session,
        )

        if (
            previous_new.message_type == MessageType.USER
            and new_msg.message_type == MessageType.ASSISTANT
        ):
            # Exactly one child survives the fork, so it is the preferred one.
            previous_new.preferred_response_id = new_msg.id

        msg_map[src.id] = new_msg
        previous_new = new_msg

    # Only root responses ask the user questions, so the map holds every
    # response that can have one; the child runs join it below.
    _copy_fork_question_requests(db_session, new_session_id, message_ids)

    # The cutoff names a message of the path (a question, a model generation
    # or a tool result), so it is mapped before the child runs join the map.
    summary_cutoff = (
        _fork_runtime_message_id(
            summary.last_summarized_message_id, message_ids, file_map
        )
        if summary is not None
        else None
    )
    if (
        summary is not None
        and summary.parent_message_id is not None
        and summary_cutoff is not None
    ):
        # Summaries live off the latest_child chain by design.
        db_session.add(
            ChatMessage(
                chat_session_id=new_session_id,
                parent_message_id=msg_map[summary.parent_message_id].id,
                last_summarized_message_id=summary_cutoff,
                message_type=MessageType.SUMMARY,
                message=remap.text(summary.message) or "",
                token_count=summary.token_count,
                time_sent=summary.time_sent,
            )
        )

    # A child run's sources are saved on the response of the root chat that
    # the run belongs to, and were cloned with it (same `doc_map`), so the
    # ids that this returns need no further link.
    path_message_ids = list(message_ids.values())
    _copy_fork_child_runs(
        db_session=db_session,
        user=user,
        new_persona_id=new_session.persona_id,
        child_runs=child_runs,
        doc_map=doc_map,
        remap=remap,
        tool_kinds=tool_kinds,
        message_ids=message_ids,
        tool_call_ids=tool_call_ids,
    )
    db_session.flush()
    if child_runs and path_message_ids:
        # An agent result that a path response accepted names the child run
        # that sent it. The child runs were copied after the path, so point
        # those inputs at the copies now.
        for item in db_session.scalars(
            select(ChatResponseItem).where(
                ChatResponseItem.chat_message_id.in_(path_message_ids)
            )
        ).all():
            if not item.inputs:
                continue
            remapped = [
                accepted.model_copy(
                    update={
                        "source_run_id": _fork_runtime_message_id(
                            accepted.source_run_id, message_ids
                        )
                        or accepted.source_run_id
                    }
                )
                for accepted in item.inputs
            ]
            if remapped != item.inputs:
                item.inputs = remapped
        db_session.flush()


def get_fork_origin_for_owner(
    db_session: Session, chat_session: ChatSession, user_id: UUID | None
) -> tuple[UUID, str | None] | None:
    """Origin (id, title) of a branch, only for its owner and only while the
    origin still exists. Hidden from non-owners viewing a shared branch."""
    origin_id = chat_session.forked_from_chat_session_id
    if origin_id is None or user_id is None or chat_session.user_id != user_id:
        return None
    origin = db_session.get(ChatSession, origin_id)
    if origin is None or origin.deleted:
        return None
    return origin.id, origin.description


def reserve_stream_id(db_session: Session) -> int:
    """A new stream ID for a stream without a new message, such as one that
    continues a suspended response. It comes from the message ID sequence, so
    it never equals another stream's ID, which is a message ID."""
    stream_id = db_session.scalar(
        select(
            func.nextval(func.pg_get_serial_sequence(ChatMessage.__tablename__, "id"))
        )
    )
    if stream_id is None:
        raise RuntimeError("The message ID sequence returned no value")
    return stream_id


def load_message_branch(
    chat_session_id: UUID,
    parent_id: int | None,
    db_session: Session,
    *,
    any_branch: bool = False,
) -> tuple[list[ChatMessage], ChatMessage]:
    """Select the requested branch before adding a user message.

    With `any_branch`, a parent off the selected branch, such as the suspended
    response of another model of a multi-model turn, brings its own ancestry.

    Fork: otherwise a parent that is in the session but off the mainline is
    adopted (see `adopt_branch_of_message`) instead of rejected. Only flushed;
    the caller's next commit saves the switch.
    """
    history = create_chat_history_chain(
        chat_session_id, db_session, prefetch_top_two_level_tool_calls=False
    )
    root = get_or_create_root_message(chat_session_id, db_session)
    if parent_id == AUTO_PLACE_AFTER_LATEST_MESSAGE:
        parent = history[-1] if history else root
    elif parent_id is None or parent_id == root.id:
        return [], root
    else:

        def index_of_parent() -> int | None:
            return next(
                (
                    index
                    for index, message in enumerate(history)
                    if message.id == parent_id
                ),
                None,
            )

        parent_index = index_of_parent()
        # The client sends from the branch it shows. A branch switch that has
        # not reached the server (e.g. a pager click still in flight) leaves
        # that branch off the mainline, so adopt it. A turn that the server
        # starts on another branch (`any_branch`) leaves the selection alone.
        if (
            parent_index is None
            and not any_branch
            and adopt_branch_of_message(
                chat_session_id=chat_session_id,
                message_id=parent_id,
                db_session=db_session,
            )
        ):
            history = create_chat_history_chain(
                chat_session_id, db_session, prefetch_top_two_level_tool_calls=False
            )
            parent_index = index_of_parent()
        if parent_index is not None:
            history = history[: parent_index + 1]
        else:
            parent_message = db_session.get(ChatMessage, parent_id)
            if (
                not any_branch
                or parent_message is None
                or parent_message.chat_session_id != chat_session_id
            ):
                raise ValueError(
                    "The new message sent is not on the latest mainline of messages"
                )
            ancestry = visible_message_ids(db_session, parent_message)[::-1]
            by_id = {
                message.id: message
                for message in db_session.scalars(
                    select(ChatMessage).where(
                        ChatMessage.id.in_(ancestry), ChatMessage.id != root.id
                    )
                )
            }
            history = [
                by_id[message_id] for message_id in ancestry if message_id in by_id
            ]
        parent = history[-1]

    response_ids = [
        message.id
        for message in history
        if message.message_type == MessageType.ASSISTANT
    ]
    if response_ids:
        db_session.scalars(
            select(ChatMessage)
            .where(ChatMessage.id.in_(response_ids))
            .options(
                load_only(ChatMessage.id),
                selectinload(ChatMessage.response_items),
                selectinload(ChatMessage.search_docs),
                selectinload(ChatMessage.tool_calls),
            )
        ).all()
    # History gives the model the skill messages of picked skills, which
    # other reads of a chat leave unloaded.
    picking_ids = [message.id for message in history if message.mentions]
    if picking_ids:
        db_session.scalars(
            select(ChatMessage)
            .where(ChatMessage.id.in_(picking_ids))
            .options(load_only(ChatMessage.id, ChatMessage.skill_messages))
        ).all()
    return history, parent


def find_summary_for_ancestry(
    db_session: Session,
    session_id: UUID,
    message_ids: list[int],
) -> ChatMessage | None:
    """Find a summary on selected ancestry; IDs must run from newest to oldest."""
    if not message_ids:
        return None
    # One array parameter keeps the query the same size however long the history is.
    ancestry = bindparam("ancestry", message_ids, type_=postgresql.ARRAY(Integer))
    return db_session.scalar(
        select(ChatMessage)
        .where(
            ChatMessage.chat_session_id == session_id,
            ChatMessage.message_type == MessageType.SUMMARY,
            ChatMessage.parent_message_id == any_(ancestry),
        )
        # Nearest ancestor first, then the newest summary on that ancestor.
        .order_by(
            func.array_position(ancestry, ChatMessage.parent_message_id),
            ChatMessage.id.desc(),
        )
        .limit(1)
    )


def checkpoint_from_summary(message: ChatMessage | None) -> CompactionCheckpoint | None:
    if message is None:
        return None
    if message.last_summarized_message_id is None:
        return None
    return CompactionCheckpoint(
        summary=message.message,
        covered_through_message_id=message.last_summarized_message_id,
    )


def find_summary_for_branch(
    db_session: Session,
    chat_history: list[ChatMessage],
) -> ChatMessage | None:
    """Find the summary on the nearest selected ancestor, regardless of save time."""
    if not chat_history:
        return None
    return find_summary_for_ancestry(
        db_session,
        chat_history[0].chat_session_id,
        [message.id for message in reversed(chat_history)],
    )


def get_selected_branch(
    session: Session, chat_session_id: UUID
) -> tuple[ChatMessage | None, ChatBranch]:
    """Return the selected latest response and the message IDs on its branch."""
    branch = (
        select(
            ChatMessage.id,
            ChatMessage.latest_child_message_id,
            literal(0).label("depth"),
        )
        .where(
            ChatMessage.chat_session_id == chat_session_id,
            ChatMessage.parent_message_id.is_(None),
        )
        .cte("selected_branch", recursive=True)
    )
    branch = branch.union_all(
        select(
            ChatMessage.id,
            ChatMessage.latest_child_message_id,
            branch.c.depth + 1,
        )
        .join(branch, ChatMessage.id == branch.c.latest_child_message_id)
        .where(
            ChatMessage.chat_session_id == chat_session_id,
            branch.c.depth < MAX_CONVERSATION_MESSAGES,
        )
    )
    message_ids = list(
        session.scalars(select(branch.c.id).order_by(branch.c.depth.desc()))
    )
    # Follow only IDs; queue checks do not need response content or tool results.
    selected = (
        session.scalar(
            select(ChatMessage)
            .where(
                ChatMessage.id == message_ids[0],
                ChatMessage.message_type == MessageType.ASSISTANT,
            )
            .options(
                load_only(
                    ChatMessage.id,
                    ChatMessage.chat_session_id,
                    ChatMessage.parent_message_id,
                    ChatMessage.response_status,
                )
            )
        )
        if message_ids
        else None
    )
    return selected, ChatBranch(
        chat_session_id=chat_session_id, message_ids=message_ids
    )


def visible_message_ids(db_session: Session, message: ChatMessage) -> list[int]:
    """Return the selected ancestry, including the current response."""
    ancestry = (
        select(
            ChatMessage.id,
            ChatMessage.parent_message_id,
            ChatMessage.chat_session_id,
            literal(0).label("depth"),
        )
        .where(ChatMessage.id == message.id)
        .cte("agent_ancestry", recursive=True)
    )
    ancestry = ancestry.union_all(
        select(
            ChatMessage.id,
            ChatMessage.parent_message_id,
            ChatMessage.chat_session_id,
            ancestry.c.depth + 1,
        )
        .join(ancestry, ChatMessage.id == ancestry.c.parent_message_id)
        .where(ancestry.c.depth < MAX_CONVERSATION_MESSAGES)
    )
    rows = TypeAdapter(list[HistoryLink]).validate_python(
        db_session.execute(select(ancestry)).mappings().all()
    )
    if any(row.chat_session_id != message.chat_session_id for row in rows):
        raise ValueError("Chat history crosses sessions")
    parents = {row.id: row.parent_message_id for row in rows}
    ids: list[int] = []
    visited: set[int] = set()
    current: int | None = message.id
    while current is not None:
        if current in visited:
            raise ValueError("Chat history contains a cycle")
        ids.append(current)
        visited.add(current)
        if current not in parents:
            raise ValueError(
                "Chat history exceeds its traversal limit or has a missing ancestor"
            )
        current = parents[current]
    return ids


def session_ancestors(
    db_session: Session, agent_ids: list[UUID]
) -> dict[UUID, SessionAncestor]:
    ancestors = (
        select(
            ChatSession.id,
            ChatSession.agent_name,
            ChatMessage.chat_session_id.label("parent_id"),
            literal(0).label("depth"),
        )
        .outerjoin(ChatMessage, ChatMessage.id == ChatSession.spawned_by_message_id)
        .where(ChatSession.id.in_(agent_ids))
        .cte("session_ancestors", recursive=True)
    )
    ancestors = ancestors.union_all(
        select(
            ChatSession.id,
            ChatSession.agent_name,
            ChatMessage.chat_session_id,
            ancestors.c.depth + 1,
        )
        .join(ancestors, ChatSession.id == ancestors.c.parent_id)
        .outerjoin(ChatMessage, ChatMessage.id == ChatSession.spawned_by_message_id)
        .where(ancestors.c.depth < MAX_AGENT_DEPTH)
    )
    rows = TypeAdapter(list[SessionAncestor]).validate_python(
        db_session.execute(select(ancestors).order_by(ancestors.c.depth.desc()))
        .mappings()
        .all()
    )
    return {row.id: row for row in rows}


def agent_ancestor_chain(
    agent_id: UUID, ancestors: dict[UUID, SessionAncestor]
) -> list[SessionAncestor]:
    """Return this agent and its parents, with a complete and acyclic ancestry."""
    chain: list[SessionAncestor] = []
    visited: set[UUID] = set()
    current: UUID | None = agent_id
    while current is not None:
        if current in visited or len(visited) > MAX_AGENT_DEPTH:
            raise ValueError("Agent hierarchy contains a cycle or exceeds its limit")
        visited.add(current)
        ancestor = ancestors.get(current)
        if ancestor is None:
            raise ValueError("Agent parent is unavailable")
        chain.append(ancestor)
        current = ancestor.parent_id
    return chain


def agent_path_from_ancestors(
    agent_id: UUID, ancestors: dict[UUID, SessionAncestor]
) -> str:
    segments = [
        ancestor.agent_name or "root"
        for ancestor in agent_ancestor_chain(agent_id, ancestors)
    ]
    return "/" + "/".join(reversed(segments))


def agent_session_path(db_session: Session, agent: ChatSession) -> str:
    if agent.spawned_by_message_id is None:
        return f"/{agent.agent_name or 'root'}"
    return agent_path_from_ancestors(
        agent.id, session_ancestors(db_session, [agent.id])
    )


def agent_subtree_ids(
    db_session: Session, chat_session_id: UUID, agent_id: UUID
) -> set[UUID]:
    """The agent and the agents below it, or empty when the agent is not one
    of the chat's agents below its root."""
    ancestors = session_ancestors(db_session, [agent_id])
    try:
        chain = agent_ancestor_chain(agent_id, ancestors)
    except ValueError:
        return set()
    if len(chain) < 2 or chain[-1].id != chat_session_id:
        return set()
    subtree = (
        select(ChatSession.id)
        .where(ChatSession.id == agent_id)
        .cte("agent_subtree", recursive=True)
    )
    # UNION stops traversal if corrupt ancestry repeats a row.
    subtree = subtree.union(
        select(ChatSession.id)
        .join(ChatMessage, ChatMessage.id == ChatSession.spawned_by_message_id)
        .join(subtree, ChatMessage.chat_session_id == subtree.c.id)
    )
    return set(db_session.scalars(select(subtree.c.id)))


def response_invocation(response: ChatMessage) -> ToolCall | None:
    """The tool call that started a child response; its question records it."""
    question = response.parent_message
    return question.invoking_tool_call if question is not None else None


def _response_ancestry_select() -> Select:
    question = aliased(ChatMessage)
    spawning_response = aliased(ChatMessage)
    return (
        select(
            ChatMessage.id.label("message_id"),
            ChatMessage.chat_session_id.label("session_id"),
            ChatMessage.response_status.label("status"),
            ChatSession.spawned_by_message_id,
            spawning_response.chat_session_id.label("parent_session_id"),
            ToolCall.parent_chat_message_id.label("parent_response_id"),
            question.parent_message_id.label("previous_response_id"),
        )
        .join(ChatSession, ChatSession.id == ChatMessage.chat_session_id)
        .outerjoin(question, question.id == ChatMessage.parent_message_id)
        .outerjoin(ToolCall, ToolCall.id == question.invoking_tool_call_id)
        .outerjoin(
            spawning_response,
            spawning_response.id == ChatSession.spawned_by_message_id,
        )
    )


def response_invocation_chain(
    db_session: Session, response_id: int
) -> list[ResponseAncestry]:
    """The response, then each response whose tool call started the one before it.

    The chain ends at the root response. Agents can message each other, so it
    can be longer than the spawn depth. Each step goes to an older response, so
    the walk ends without a length limit. Empty when the response is missing.
    """
    chain = (
        _response_ancestry_select()
        .where(ChatMessage.id == response_id)
        .cte("response_invocation_chain", recursive=True)
    )
    chain = chain.union_all(
        _response_ancestry_select()
        .join(chain, ChatMessage.id == chain.c.parent_response_id)
        .where(
            chain.c.spawned_by_message_id.is_not(None),
            ChatMessage.id < chain.c.message_id,
        )
    )
    rows = TypeAdapter(list[ResponseAncestry]).validate_python(
        db_session.execute(select(chain).order_by(chain.c.message_id.desc()))
        .mappings()
        .all()
    )
    if rows and rows[-1].spawned_by_message_id is not None:
        raise ValueError("Child response is missing its invocation")
    return rows


def ownership_root_id(db_session: Session, response_id: int) -> int | None:
    """The newest turn root that the response's run depends on.

    A child run depends on the turn whose tool call started it and on the turns
    of its previous runs. Another turn can continue an agent, so a previous run
    can belong to a later turn than the invocation. All of these roots are on
    one branch, so the newest is the latest. None when the response is missing.
    """
    question = aliased(ChatMessage)
    nodes = (
        select(
            ChatMessage.id.label("message_id"),
            ChatSession.spawned_by_message_id,
            ToolCall.parent_chat_message_id.label("invoker_id"),
            question.parent_message_id.label("previous_id"),
        )
        .join(ChatSession, ChatSession.id == ChatMessage.chat_session_id)
        .outerjoin(question, question.id == ChatMessage.parent_message_id)
        .outerjoin(ToolCall, ToolCall.id == question.invoking_tool_call_id)
    )
    walk = nodes.where(ChatMessage.id == response_id).cte(
        "ownership_root_walk", recursive=True
    )
    # Each step goes to an older response, so the walk ends.
    walk = walk.union(
        nodes.join(
            walk,
            or_(
                ChatMessage.id == walk.c.invoker_id,
                ChatMessage.id == walk.c.previous_id,
            ),
        ).where(
            walk.c.spawned_by_message_id.is_not(None),
            ChatMessage.id < walk.c.message_id,
        )
    )
    return db_session.scalar(
        select(func.max(walk.c.message_id)).where(
            walk.c.spawned_by_message_id.is_(None)
        )
    )


def root_response_id(db_session: Session, response: ChatMessage) -> int:
    """The newest turn root of the response's run; see `ownership_root_id`."""
    root_id = ownership_root_id(db_session, response.id)
    if root_id is None:
        raise ValueError("Response is unavailable")
    return root_id


def response_on_branch(
    db_session: Session, response: ChatMessage, branch_ids: Collection[int]
) -> bool:
    """Whether the turns that the response's run depends on are on the branch.

    A child run belongs to every later turn of the branch that started it.
    """
    return root_response_id(db_session, response) in branch_ids


def parent_session_id(db_session: Session, session: ChatSession) -> UUID | None:
    if session.spawned_by_message_id is None:
        return None
    parent_id = db_session.scalar(
        select(ChatMessage.chat_session_id).where(
            ChatMessage.id == session.spawned_by_message_id
        )
    )
    if parent_id is None:
        raise ValueError("Agent creation message is unavailable")
    return parent_id


def add_chat_session__no_commit(db_session: Session, row: ChatSession) -> None:
    db_session.add(row)
