"use client";

import { IconLoader } from "@opal/loaders";
import { useMemo, useState } from "react";
import { useFormatter, useTranslations } from "next-intl";
import type { ProjectFile } from "@/lib/projects/types";
import { UserFileStatus } from "@/lib/projects/types";
import { isFilePending } from "@/lib/projects/utils";
import { isImageFile } from "@/lib/utils";
import { cn } from "@opal/utils";
import { InputCheckbox } from "@opal/components";
import { SvgFileText, SvgX } from "@opal/icons";
import { Interactive, Hoverable } from "@opal/core";
import { AttachmentItemButton, ProgressRing } from "@opal/components";
import { Section } from "@opal/layouts";
import { useUploadProgress } from "@/lib/projects/hooks";

interface RemovableProps {
  onRemove?: () => void;
  children: React.ReactNode;
}

function Removable({ onRemove, children }: RemovableProps) {
  const t = useTranslations("cards");

  if (!onRemove) {
    return <>{children}</>;
  }

  return (
    <Hoverable.Root group="fileCard" width="fit">
      <div className="relative">
        <div
          className={cn(
            "absolute -start-2 -top-2 z-10",
            "pointer-events-none focus-within:pointer-events-auto"
          )}
        >
          <Hoverable.Item group="fileCard" variant="appear-on-hover">
            <button
              type="button"
              onClick={(e) => {
                e.stopPropagation();
                onRemove();
              }}
              title={t("file.remove.label")}
              aria-label={t("file.remove.label")}
              className={cn(
                "h-4 w-4",
                "flex items-center justify-center",
                "rounded-04 border border-border text-[11px]",
                "bg-background-neutral-inverted-01 text-text-inverted-05 shadow-xs",
                "pointer-events-auto",
                "hover:opacity-90"
              )}
            >
              <SvgX className="h-3 w-3 stroke-text-inverted-03" />
            </button>
          </Hoverable.Item>
        </div>
        {children}
      </div>
    </Hoverable.Root>
  );
}

interface FileThumbnailProps {
  className: string;
  label: string;
  onClick?: () => void;
  children: React.ReactNode;
}

/** Renders the thumbnail as a button only when it can be opened. */
function FileThumbnail({
  className,
  label,
  onClick,
  children,
}: FileThumbnailProps) {
  if (!onClick) return <div className={className}>{children}</div>;

  return (
    <button
      type="button"
      className={className}
      aria-label={label}
      onClick={onClick}
    >
      {children}
    </button>
  );
}

interface ImageFileCardProps {
  file: ProjectFile;
  imageUrl: string | null;
  removeFile?: (fileId: string) => void;
  onFileClick?: (file: ProjectFile) => void;
  isProcessing?: boolean;
  compact?: boolean;
  removable: boolean;
  uploadProgress: number | undefined;
}
function ImageFileCard({
  file,
  imageUrl,
  removeFile,
  onFileClick,
  isProcessing = false,
  compact = false,
  removable,
  uploadProgress,
}: ImageFileCardProps) {
  const sizeClass = compact ? "h-11 w-11" : "h-20 w-20";
  const loaderSize = compact ? "h-5 w-5" : "h-8 w-8";
  const iconSize = compact ? "h-5 w-5" : "h-8 w-8";
  const [imgError, setImgError] = useState(false);

  return (
    <Removable
      onRemove={removeFile && removable ? () => removeFile(file.id) : undefined}
    >
      <FileThumbnail
        className={cn(
          sizeClass,
          "rounded-08 border border-border-01",
          isProcessing && "bg-background-neutral-02",
          onFileClick && !isProcessing && "cursor-pointer hover:opacity-90"
        )}
        label={file.name}
        onClick={
          onFileClick && !isProcessing ? () => onFileClick(file) : undefined
        }
      >
        {uploadProgress !== undefined ? (
          <Section>
            <ProgressRing value={uploadProgress} max={1} />
          </Section>
        ) : isProcessing || !imageUrl ? (
          <div className="h-full w-full flex items-center justify-center">
            <IconLoader className={loaderSize} />
          </div>
        ) : imgError ? (
          <div className="h-full w-full flex items-center justify-center">
            <SvgFileText className={iconSize} />
          </div>
        ) : (
          <img
            src={imageUrl}
            alt={file.name}
            className="h-full w-full object-cover rounded-08"
            onError={() => setImgError(true)}
          />
        )}
      </FileThumbnail>
    </Removable>
  );
}

export interface FileCardProps {
  file: ProjectFile;
  removeFile?: (fileId: string) => void;
  onFileClick?: (file: ProjectFile) => void;
  compactImages?: boolean;
  onToggleIndexForLater?: (fileId: string, checked: boolean) => void;
  /** Shows the remove control during the upload; `removeFile` must cancel it. */
  removableWhileUploading?: boolean;
}
export function FileCard({
  file,
  removeFile,
  onFileClick,
  compactImages = false,
  onToggleIndexForLater,
  removableWhileUploading = false,
}: FileCardProps) {
  const t = useTranslations("cards");
  const format = useFormatter();
  const typeLabel = useMemo(() => {
    const name = String(file.name || "");
    const lastDotIndex = name.lastIndexOf(".");
    if (lastDotIndex <= 0 || lastDotIndex === name.length - 1) {
      return "";
    }
    return name.slice(lastDotIndex + 1).toUpperCase();
  }, [file.name]);

  const isImage = useMemo(() => {
    return isImageFile(file.name);
  }, [file.name]);

  const imageUrl = useMemo(() => {
    if (isImage && file.file_id) {
      return `/api/chat/file/${file.file_id}`;
    }
    return null;
  }, [isImage, file.file_id]);

  const isProcessing = isFilePending(file.status);

  const isUploading = String(file.status) === UserFileStatus.UPLOADING;
  // Fork: a raw chat upload (`beginChatUpload`) has no cancellable request,
  // so it stays in place until it is uploaded, as before.
  const removable =
    !isUploading ||
    (removableWhileUploading && file.attachment_source !== "upload");
  const progress = useUploadProgress(file.id);
  const uploadProgress =
    isUploading && progress !== undefined && progress < 1
      ? progress
      : undefined;

  // Fork: "Index for later" on a raw chat upload, once it is uploaded.
  const showIndexForLaterCheckbox =
    onToggleIndexForLater &&
    file.attachment_source === "upload" &&
    !isUploading;
  // For images, always show the larger preview layout (even while processing)
  const cardContent = isImage ? (
    <ImageFileCard
      file={file}
      imageUrl={imageUrl}
      removeFile={removeFile}
      onFileClick={onFileClick}
      isProcessing={isProcessing}
      compact={compactImages}
      removable={removable}
      uploadProgress={uploadProgress}
    />
  ) : (
    <Removable
      onRemove={removeFile && removable ? () => removeFile(file.id) : undefined}
    >
      <div className="min-w-0 max-w-48">
        <Interactive.Container border size="fit" width="full">
          <AttachmentItemButton
            presentational
            icon={isProcessing ? IconLoader : SvgFileText}
            title={file.name}
            description={
              uploadProgress !== undefined
                ? format.number(Math.floor(uploadProgress * 100) / 100, {
                    style: "percent",
                    maximumFractionDigits: 0,
                  })
                : isUploading
                  ? t("file.uploading.description")
                  : isProcessing
                    ? t("file.processing.description")
                    : typeLabel
            }
          />
        </Interactive.Container>
      </div>
    </Removable>
  );

  if (!showIndexForLaterCheckbox) {
    return cardContent;
  }

  return (
    <div className="flex flex-col gap-1">
      {cardContent}
      <label className="flex items-center gap-1 px-1 text-xs text-text-03">
        <InputCheckbox
          checked={Boolean(file.index_for_later)}
          onCheckedChange={(checked) => onToggleIndexForLater(file.id, checked)}
          aria-label={`Index ${file.name} for later`}
        />
        <span>Index for later</span>
      </label>
    </div>
  );
}
