/**
 * Word chapter merge section (`context/word-merge-spec.md`).
 *
 * The user collects two to twenty chapters, gives each one a title, and orders
 * them. Confirming validates the list and opens the existing
 * `ExportSettingsDialog`; the same formatting options and optional letterhead
 * image as the single-document export are collected there. Nothing is uploaded
 * until the settings are confirmed, and the merger never touches the correction
 * API or an LLM.
 */

import { useCallback, useRef, useState } from "react";

import { downloadBlob } from "./download";
import ExportSettingsDialog from "./ExportSettingsDialog";
import {
  CorrectionApiError,
  MAX_CHAPTER_FILE_BYTES,
  MAX_MERGE_CHAPTERS,
  MAX_MERGE_TOTAL_BYTES,
  MERGE_FILENAME,
  MIN_MERGE_CHAPTERS,
  requestDocxMerge,
  type ExportOptions,
} from "./api";

export const MERGE_HEADING = "ادغام فصل‌های Word";
export const MERGE_DIALOG_DESCRIPTION =
  "ظاهر فایل Word نهایی را انتخاب کنید؛ فصل‌ها به ترتیب نمایش ادغام می‌شوند.";
export const MERGE_SUBMIT_LABEL = "ادامه و تنظیمات خروجی";
export const MERGE_ADD_LABEL = "+ افزودن فصل";
export const MERGE_REMOVE_LABEL = "حذف فصل";
export const MERGE_MOVE_UP_LABEL = "انتقال به بالا";
export const MERGE_MOVE_DOWN_LABEL = "انتقال به پایین";
export const MERGE_TITLE_REQUIRED = "عنوان همهٔ فصل‌ها را وارد کنید.";
export const MERGE_FILE_REQUIRED = "برای همهٔ فصل‌ها یک فایل Word انتخاب کنید.";
export const MERGE_FILE_TYPE_MESSAGE =
  "فقط فایل‌های Word با پسوند .docx پذیرفته می‌شوند.";
export const MERGE_FILE_SIZE_MESSAGE =
  "حجم هر فایل فصل باید حداکثر ۱۰ مگابایت باشد.";
export const MERGE_TOTAL_SIZE_MESSAGE =
  "حجم مجموع فایل‌های فصل‌ها باید حداکثر ۴۰ مگابایت باشد.";
export const MERGE_ERROR_MESSAGE =
  "ادغام فصل‌ها ممکن نشد. لطفاً دوباره تلاش کنید.";
export const MERGE_SUCCESS_MESSAGE = "فایل ادغام‌شده دانلود شد.";
export const MERGE_LOADING_LABEL = "در حال ساخت فایل…";

interface ChapterEntry {
  id: number;
  title: string;
  file: File | null;
  /** Per-entry message for a file that was selected but cannot be merged. */
  fileError: string;
}

let nextChapterId = 3;

function initialChapters(): ChapterEntry[] {
  return [
    { id: 1, title: "", file: null, fileError: "" },
    { id: 2, title: "", file: null, fileError: "" },
  ];
}

export default function WordMerge() {
  const [chapters, setChapters] = useState<ChapterEntry[]>(initialChapters);
  const [validationMessage, setValidationMessage] = useState("");
  const [exportOpen, setExportOpen] = useState(false);
  const [merging, setMerging] = useState(false);
  const [mergeError, setMergeError] = useState("");
  const [mergeDone, setMergeDone] = useState(false);
  // Ids stay unique for the component's lifetime, even after removals.
  const idRef = useRef(nextChapterId);

  const clearMessages = useCallback(() => {
    setValidationMessage("");
    setMergeError("");
    setMergeDone(false);
  }, []);

  const updateChapter = useCallback(
    (id: number, change: Partial<ChapterEntry>) => {
      setChapters((current) =>
        current.map((chapter) =>
          chapter.id === id ? { ...chapter, ...change } : chapter,
        ),
      );
    },
    [],
  );

  const handleTitleChange = (id: number, title: string) => {
    updateChapter(id, { title });
    clearMessages();
  };

  const handleFileChange = (id: number, file: File | undefined) => {
    clearMessages();
    if (file === undefined) {
      return;
    }

    if (!file.name.toLowerCase().endsWith(".docx")) {
      updateChapter(id, { file: null, fileError: MERGE_FILE_TYPE_MESSAGE });
      return;
    }

    if (file.size > MAX_CHAPTER_FILE_BYTES) {
      updateChapter(id, { file: null, fileError: MERGE_FILE_SIZE_MESSAGE });
      return;
    }

    updateChapter(id, { file, fileError: "" });
  };

  const addChapter = () => {
    if (chapters.length >= MAX_MERGE_CHAPTERS) {
      return;
    }
    clearMessages();
    const id = idRef.current;
    idRef.current += 1;
    setChapters((current) => [
      ...current,
      { id, title: "", file: null, fileError: "" },
    ]);
  };

  const removeChapter = (id: number) => {
    setChapters((current) => {
      if (current.length <= MIN_MERGE_CHAPTERS) {
        return current;
      }
      return current.filter((chapter) => chapter.id !== id);
    });
    clearMessages();
  };

  const moveChapter = (index: number, offset: number) => {
    setChapters((current) => {
      const target = index + offset;
      if (target < 0 || target >= current.length) {
        return current;
      }
      const reordered = [...current];
      [reordered[index], reordered[target]] = [
        reordered[target],
        reordered[index],
      ];
      return reordered;
    });
    clearMessages();
  };

  const handleContinue = () => {
    if (chapters.some((chapter) => chapter.fileError !== "")) {
      setValidationMessage("");
      return;
    }
    if (chapters.some((chapter) => chapter.title.trim() === "")) {
      setValidationMessage(MERGE_TITLE_REQUIRED);
      return;
    }
    if (chapters.some((chapter) => chapter.file === null)) {
      setValidationMessage(MERGE_FILE_REQUIRED);
      return;
    }

    const totalBytes = chapters.reduce(
      (sum, chapter) => sum + (chapter.file?.size ?? 0),
      0,
    );
    if (totalBytes > MAX_MERGE_TOTAL_BYTES) {
      setValidationMessage(MERGE_TOTAL_SIZE_MESSAGE);
      return;
    }

    setValidationMessage("");
    setMergeDone(false);
    setExportOpen(true);
  };

  const handleConfirm = async (
    options: ExportOptions,
    headerImageBase64?: string,
  ) => {
    if (merging) {
      return;
    }

    const selected = chapters.flatMap((chapter) =>
      chapter.file === null
        ? []
        : [{ title: chapter.title.trim(), file: chapter.file }],
    );
    if (selected.length !== chapters.length) {
      return;
    }

    setExportOpen(false);
    setMerging(true);
    setMergeError("");
    setMergeDone(false);

    try {
      const file = await requestDocxMerge(selected, options, headerImageBase64);
      downloadBlob(file, MERGE_FILENAME);
      setMergeDone(true);
    } catch (error) {
      setMergeError(
        error instanceof CorrectionApiError ? error.message : MERGE_ERROR_MESSAGE,
      );
    } finally {
      setMerging(false);
    }
  };

  const canAdd = chapters.length < MAX_MERGE_CHAPTERS;
  const canRemove = chapters.length > MIN_MERGE_CHAPTERS;

  return (
    <section className="merge">
      <h2 className="merge__heading">{MERGE_HEADING}</h2>
      <p className="merge__intro">
        چند فصل Word را انتخاب کنید و به هر فصل یک عنوان بدهید؛ فایل نهایی به
        ترتیب نمایش همین فهرست ساخته می‌شود. فقط متن پاراگراف‌های معمولی منتقل
        می‌شود و جدول‌ها، تصاویر و قالب‌بندی اصلی فایل‌ها حفظ نمی‌شوند.
      </p>

      <ol className="chapters">
        {chapters.map((chapter, index) => (
          <li key={chapter.id} className="chapter">
            <div className="chapter__header">
              <span className="chapter__title">فصل {index + 1}</span>
              <div className="chapter__controls">
                <button
                  type="button"
                  className="button--ghost"
                  onClick={() => moveChapter(index, -1)}
                  disabled={index === 0 || merging}
                  aria-label={MERGE_MOVE_UP_LABEL}
                >
                  ↑
                </button>
                <button
                  type="button"
                  className="button--ghost"
                  onClick={() => moveChapter(index, 1)}
                  disabled={index === chapters.length - 1 || merging}
                  aria-label={MERGE_MOVE_DOWN_LABEL}
                >
                  ↓
                </button>
                <button
                  type="button"
                  className="button--ghost"
                  onClick={() => removeChapter(chapter.id)}
                  disabled={!canRemove || merging}
                >
                  {MERGE_REMOVE_LABEL}
                </button>
              </div>
            </div>

            <div className="chapter__fields">
              <label htmlFor={`chapter-title-${chapter.id}`}>
                عنوان فصل {index + 1}
              </label>
              <input
                id={`chapter-title-${chapter.id}`}
                type="text"
                className="chapter__input"
                value={chapter.title}
                placeholder="مثلاً فصل اول: مقدمه"
                onChange={(event) =>
                  handleTitleChange(chapter.id, event.target.value)
                }
                disabled={merging}
              />

              <label htmlFor={`chapter-file-${chapter.id}`}>
                فایل فصل {index + 1} (.docx)
              </label>
              <input
                id={`chapter-file-${chapter.id}`}
                type="file"
                className="chapter__file-input"
                accept=".docx"
                aria-invalid={chapter.fileError !== ""}
                onChange={(event) => {
                  handleFileChange(chapter.id, event.target.files?.[0]);
                  // Allow choosing the same file again after a rejection.
                  event.target.value = "";
                }}
                disabled={merging}
              />
              {chapter.file !== null && (
                <p className="chapter__filename">{chapter.file.name}</p>
              )}
              {chapter.fileError !== "" && (
                <p className="field-error" role="alert">
                  {chapter.fileError}
                </p>
              )}
            </div>
          </li>
        ))}
      </ol>

      <div className="merge__actions">
        <button
          type="button"
          className="button--ghost"
          onClick={addChapter}
          disabled={!canAdd || merging}
        >
          {MERGE_ADD_LABEL}
        </button>
        <button
          type="button"
          className="button"
          onClick={handleContinue}
          disabled={merging}
        >
          {merging ? MERGE_LOADING_LABEL : MERGE_SUBMIT_LABEL}
        </button>
      </div>

      {validationMessage !== "" && (
        <p className="field-error" role="alert">
          {validationMessage}
        </p>
      )}
      {mergeError !== "" && (
        <p className="error" role="alert">
          {mergeError}
        </p>
      )}
      {mergeDone && (
        <p className="merge__success" role="status">
          {MERGE_SUCCESS_MESSAGE}
        </p>
      )}

      {exportOpen && (
        <ExportSettingsDialog
          description={MERGE_DIALOG_DESCRIPTION}
          onConfirm={handleConfirm}
          onDismiss={() => setExportOpen(false)}
        />
      )}
    </section>
  );
}
