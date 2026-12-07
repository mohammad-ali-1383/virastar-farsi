/**
 * Tests for the Word chapter merge section (`context/word-merge-spec.md`).
 *
 * The real `App` and the shared settings dialog are used with a stubbed
 * `fetch`, so the assertions cover the actual user workflow: chapter entries,
 * reordering, validation, the reused export modal, the multipart request the
 * browser sends, and the single downloaded file.
 */

import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import App from "./App";
import { EXPORT_DIALOG_TITLE } from "./ExportSettingsDialog";
import {
  MERGE_ADD_LABEL,
  MERGE_DIALOG_DESCRIPTION,
  MERGE_FILE_REQUIRED,
  MERGE_FILE_SIZE_MESSAGE,
  MERGE_FILE_TYPE_MESSAGE,
  MERGE_HEADING,
  MERGE_MOVE_DOWN_LABEL,
  MERGE_MOVE_UP_LABEL,
  MERGE_REMOVE_LABEL,
  MERGE_SUBMIT_LABEL,
  MERGE_SUCCESS_MESSAGE,
  MERGE_TITLE_REQUIRED,
  MERGE_TOTAL_SIZE_MESSAGE,
} from "./WordMerge";
import { MERGE_FILENAME, NETWORK_ERROR_MESSAGE } from "./api";

const MERGE_URL_SUFFIX = "/api/v1/merge-docx";
const CORRECT_URL_SUFFIX = "/api/v1/correct";
const MERGE_TAB_LABEL = "ادغام فصل‌های Word";
const EXPORT_CONFIRM_LABEL = "ساخت و دریافت فایل";
const HEADER_IMAGE_LABEL = "سربرگ صفحات (اختیاری)";

interface MergeReply {
  ok: boolean;
  status: number;
  blob?: () => Promise<Blob>;
  json?: () => Promise<unknown>;
}

let fetchMock: ReturnType<typeof vi.fn>;
let clickSpy: ReturnType<typeof vi.spyOn>;
const createObjectURL = vi.fn(() => "blob:mock-merge");
const revokeObjectURL = vi.fn();

const SUCCESS_REPLY: MergeReply = {
  ok: true,
  status: 200,
  blob: async () => new Blob(["PK"], { type: "application/octet-stream" }),
};

function stubApi(reply: MergeReply = SUCCESS_REPLY): void {
  fetchMock = vi.fn(async (input: RequestInfo | URL) => {
    if (String(input).endsWith(MERGE_URL_SUFFIX)) {
      return reply as unknown as Response;
    }
    return {
      ok: true,
      status: 200,
      json: async () => ({ corrected_text: "متن اصلاح‌شده" }),
    } as unknown as Response;
  });
  vi.stubGlobal("fetch", fetchMock);
}

type User = ReturnType<typeof userEvent.setup>;

function chapterFile(name = "chapter.docx"): File {
  return new File([new Uint8Array([1, 2, 3])], name, {
    type: "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
  });
}

function sizedChapterFile(name: string, size: number): File {
  const file = chapterFile(name);
  // The limit is about the reported size, so tests need no large buffers.
  Object.defineProperty(file, "size", { value: size });
  return file;
}

function headerImageFile(): File {
  return new File([new Uint8Array([1, 2, 3])], "letterhead.png", {
    type: "image/png",
  });
}

function titleInput(index: number): HTMLInputElement {
  return screen.getByLabelText(`عنوان فصل ${index}`) as HTMLInputElement;
}

function fileInput(index: number): HTMLInputElement {
  return screen.getByLabelText(`فایل فصل ${index} (.docx)`) as HTMLInputElement;
}

async function openMerge(user: User): Promise<void> {
  render(<App />);
  await user.click(screen.getByRole("button", { name: MERGE_TAB_LABEL }));
}

async function fillChapter(
  user: User,
  index: number,
  title: string,
  file = chapterFile(`chapter-${index}.docx`),
): Promise<void> {
  await user.type(titleInput(index), title);
  await user.upload(fileInput(index), file);
}

async function fillTwoChapters(user: User): Promise<void> {
  await fillChapter(user, 1, "فصل اول");
  await fillChapter(user, 2, "فصل دوم");
}

function mergeCall(): [string, RequestInit] | undefined {
  return fetchMock.mock.calls.find(([input]) =>
    String(input).endsWith(MERGE_URL_SUFFIX),
  ) as [string, RequestInit] | undefined;
}

function mergeBody(): FormData {
  const call = mergeCall();
  expect(call).toBeDefined();
  return call?.[1].body as FormData;
}

function parsedChapters(): Array<{ title: string; file_index: number }> {
  return JSON.parse(String(mergeBody().get("chapters"))) as Array<{
    title: string;
    file_index: number;
  }>;
}

function parsedOptions(): Record<string, unknown> {
  return JSON.parse(String(mergeBody().get("options"))) as Record<string, unknown>;
}

function uploadedFiles(): File[] {
  return mergeBody().getAll("chapter_files") as File[];
}

describe("Word chapter merge", () => {
  beforeEach(() => {
    stubApi();
    Object.defineProperty(window.URL, "createObjectURL", {
      value: createObjectURL,
      configurable: true,
    });
    Object.defineProperty(window.URL, "revokeObjectURL", {
      value: revokeObjectURL,
      configurable: true,
    });
    clickSpy = vi
      .spyOn(HTMLAnchorElement.prototype, "click")
      .mockImplementation(() => {});
  });

  afterEach(() => {
    cleanup();
    vi.unstubAllGlobals();
    createObjectURL.mockClear();
    revokeObjectURL.mockClear();
    delete (window.URL as unknown as Record<string, unknown>).createObjectURL;
    delete (window.URL as unknown as Record<string, unknown>).revokeObjectURL;
  });

  it("is reachable from the website and starts with two chapter entries", async () => {
    const user = userEvent.setup();
    await openMerge(user);

    expect(screen.getByRole("heading", { name: MERGE_HEADING })).toBeTruthy();
    expect(titleInput(1)).toBeTruthy();
    expect(titleInput(2)).toBeTruthy();
    expect(fileInput(1)).toBeTruthy();
    expect(fileInput(2)).toBeTruthy();
    expect(screen.getAllByRole("button", { name: MERGE_REMOVE_LABEL })).toHaveLength(
      2,
    );
    // The minimum of two chapters is enforced from the start.
    for (const button of screen.getAllByRole("button", { name: MERGE_REMOVE_LABEL })) {
      expect((button as HTMLButtonElement).disabled).toBe(true);
    }
  });

  it("adds chapters up to twenty and then stops", async () => {
    const user = userEvent.setup();
    await openMerge(user);

    const add = screen.getByRole("button", { name: MERGE_ADD_LABEL });
    for (let index = 0; index < 18; index += 1) {
      await user.click(add);
    }

    expect(screen.getAllByLabelText(/^عنوان فصل \d+$/)).toHaveLength(20);
    expect((add as HTMLButtonElement).disabled).toBe(true);
    await user.click(add);
    expect(screen.getAllByLabelText(/^عنوان فصل \d+$/)).toHaveLength(20);
  });

  it("removes an added chapter but never drops below two", async () => {
    const user = userEvent.setup();
    await openMerge(user);

    await user.click(screen.getByRole("button", { name: MERGE_ADD_LABEL }));
    const remove = screen.getAllByRole("button", { name: MERGE_REMOVE_LABEL });
    expect(remove).toHaveLength(3);
    expect((remove[0] as HTMLButtonElement).disabled).toBe(false);

    await user.click(remove[1]);
    expect(screen.getAllByLabelText(/^عنوان فصل \d+$/)).toHaveLength(2);
    for (const button of screen.getAllByRole("button", { name: MERGE_REMOVE_LABEL })) {
      expect((button as HTMLButtonElement).disabled).toBe(true);
    }
  });

  it("moves chapters up and down in the displayed order", async () => {
    const user = userEvent.setup();
    await openMerge(user);

    await user.click(screen.getByRole("button", { name: MERGE_ADD_LABEL }));
    await fillChapter(user, 1, "اول");
    await fillChapter(user, 2, "دوم");
    await fillChapter(user, 3, "سوم");

    // First is already at the top; last already at the bottom.
    const upButtons = screen.getAllByRole("button", { name: MERGE_MOVE_UP_LABEL });
    const downButtons = screen.getAllByRole("button", { name: MERGE_MOVE_DOWN_LABEL });
    expect((upButtons[0] as HTMLButtonElement).disabled).toBe(true);
    expect((downButtons[2] as HTMLButtonElement).disabled).toBe(true);

    await user.click(downButtons[0]);
    expect(titleInput(1).value).toBe("دوم");
    expect(titleInput(2).value).toBe("اول");
    expect(titleInput(3).value).toBe("سوم");

    await user.click(screen.getAllByRole("button", { name: MERGE_MOVE_UP_LABEL })[2]);
    expect(titleInput(1).value).toBe("دوم");
    expect(titleInput(2).value).toBe("سوم");
    expect(titleInput(3).value).toBe("اول");
  });

  it("shows the selected filename and replaces it when another file is chosen", async () => {
    const user = userEvent.setup();
    await openMerge(user);

    await user.upload(fileInput(1), chapterFile("first.docx"));
    expect(await screen.findByText("first.docx")).toBeTruthy();

    await user.upload(fileInput(1), chapterFile("replacement.docx"));
    expect(await screen.findByText("replacement.docx")).toBeTruthy();
    expect(screen.queryByText("first.docx")).toBeNull();
  });

  it("requires a title and a file before opening the settings modal", async () => {
    const user = userEvent.setup();
    await openMerge(user);

    await user.click(screen.getByRole("button", { name: MERGE_SUBMIT_LABEL }));
    expect(screen.getByRole("alert").textContent).toBe(MERGE_TITLE_REQUIRED);
    expect(screen.queryByRole("dialog")).toBeNull();

    await user.type(titleInput(1), "فصل اول");
    await user.type(titleInput(2), "فصل دوم");
    await user.click(screen.getByRole("button", { name: MERGE_SUBMIT_LABEL }));
    expect(screen.getByRole("alert").textContent).toBe(MERGE_FILE_REQUIRED);
    expect(screen.queryByRole("dialog")).toBeNull();
    // No upload happened yet.
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it("rejects a non-docx file and an oversized file with Persian messages", async () => {
    const user = userEvent.setup();
    await openMerge(user);

    fireEvent.change(fileInput(1), {
      target: { files: [chapterFile("chapter.pdf")] },
    });
    expect(await screen.findByText(MERGE_FILE_TYPE_MESSAGE)).toBeTruthy();
    expect(screen.queryByText("chapter.pdf")).toBeNull();

    fireEvent.change(fileInput(1), {
      target: {
        files: [
          new File([new Uint8Array(10 * 1024 * 1024 + 1)], "big.docx", {
            type: "application/msword",
          }),
        ],
      },
    });
    expect(await screen.findByText(MERGE_FILE_SIZE_MESSAGE)).toBeTruthy();

    // A rejected file never counts as a selection.
    await user.type(titleInput(1), "فصل اول");
    await user.type(titleInput(2), "فصل دوم");
    await user.upload(fileInput(2), chapterFile("ok.docx"));
    await user.click(screen.getByRole("button", { name: MERGE_SUBMIT_LABEL }));
    expect(screen.queryByRole("dialog")).toBeNull();
  });

  it("enforces the 40 MiB aggregate upload limit in the browser", async () => {
    const user = userEvent.setup();
    await openMerge(user);

    const eightMiB = 8 * 1024 * 1024;
    for (let index = 0; index < 3; index += 1) {
      await user.click(screen.getByRole("button", { name: MERGE_ADD_LABEL }));
    }
    for (let index = 1; index <= 5; index += 1) {
      await fillChapter(
        user,
        index,
        `فصل ${index}`,
        sizedChapterFile(`chapter-${index}.docx`, eightMiB),
      );
    }

    // Exactly 40 MiB is allowed and opens the shared settings modal.
    await user.click(screen.getByRole("button", { name: MERGE_SUBMIT_LABEL }));
    expect(screen.getByRole("dialog")).toBeTruthy();
    await user.keyboard("{Escape}");
    expect(screen.queryByRole("dialog")).toBeNull();

    // One more chapter pushes the total over the limit: nothing is sent.
    await user.click(screen.getByRole("button", { name: MERGE_ADD_LABEL }));
    await fillChapter(
      user,
      6,
      "فصل ۶",
      sizedChapterFile("chapter-6.docx", 1024 * 1024),
    );
    await user.click(screen.getByRole("button", { name: MERGE_SUBMIT_LABEL }));

    expect(screen.getByText(MERGE_TOTAL_SIZE_MESSAGE)).toBeTruthy();
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it("reuses the existing export modal and merges the chapters in order", async () => {
    const user = userEvent.setup();
    await openMerge(user);
    await fillTwoChapters(user);

    await user.click(screen.getByRole("button", { name: MERGE_SUBMIT_LABEL }));

    expect(screen.getByRole("dialog", { name: EXPORT_DIALOG_TITLE })).toBeTruthy();
    expect(screen.getByText(MERGE_DIALOG_DESCRIPTION)).toBeTruthy();

    await user.click(screen.getByRole("button", { name: EXPORT_CONFIRM_LABEL }));

    await waitFor(() => expect(mergeCall()).toBeDefined());
    const [url, init] = mergeCall() as [string, RequestInit];
    expect(String(url).endsWith(MERGE_URL_SUFFIX)).toBe(true);
    expect(init.method).toBe("POST");
    // The browser owns the multipart boundary, so no Content-Type is forced.
    expect(init.headers).toBeUndefined();

    expect(parsedChapters()).toEqual([
      { title: "فصل اول", file_index: 0 },
      { title: "فصل دوم", file_index: 1 },
    ]);
    expect(uploadedFiles().map((file) => file.name)).toEqual([
      "chapter-1.docx",
      "chapter-2.docx",
    ]);

    expect(screen.queryByRole("dialog")).toBeNull();
    await waitFor(() => expect(clickSpy).toHaveBeenCalledTimes(1));
    const anchor = clickSpy.mock.instances[0] as unknown as HTMLAnchorElement;
    expect(anchor.download).toBe(MERGE_FILENAME);
    expect(createObjectURL).toHaveBeenCalledTimes(1);
    expect(await screen.findByText(MERGE_SUCCESS_MESSAGE)).toBeTruthy();
  });

  it("sends the chosen options and letterhead to the merge endpoint", async () => {
    const user = userEvent.setup();
    await openMerge(user);
    await fillTwoChapters(user);
    await user.click(screen.getByRole("button", { name: MERGE_SUBMIT_LABEL }));

    await user.selectOptions(screen.getByLabelText("فونت"), "Tahoma");
    await user.selectOptions(screen.getByLabelText("اندازه قلم"), "18");
    await user.selectOptions(screen.getByLabelText("حاشیهٔ صفحه"), "wide");
    await user.click(screen.getByLabelText("کادر دور صفحه"));
    await user.upload(
      screen.getByLabelText(HEADER_IMAGE_LABEL),
      headerImageFile(),
    );
    expect(await screen.findByText("letterhead.png")).toBeTruthy();

    await user.click(screen.getByRole("button", { name: EXPORT_CONFIRM_LABEL }));

    await waitFor(() => expect(mergeCall()).toBeDefined());
    expect(parsedOptions()).toEqual({
      font: "Tahoma",
      font_size: 18,
      line_spacing: 1.5,
      alignment: "justify",
      margins: "wide",
      page_numbers: true,
      page_number_position: "center",
      page_border: true,
      header_image_base64: "AQID",
    });
    await waitFor(() => expect(clickSpy).toHaveBeenCalledTimes(1));
  });

  it("never calls the correction endpoint", async () => {
    const user = userEvent.setup();
    await openMerge(user);
    await fillTwoChapters(user);
    await user.click(screen.getByRole("button", { name: MERGE_SUBMIT_LABEL }));
    await user.click(screen.getByRole("button", { name: EXPORT_CONFIRM_LABEL }));

    await waitFor(() => expect(mergeCall()).toBeDefined());
    expect(
      fetchMock.mock.calls.filter(([input]) =>
        String(input).endsWith(CORRECT_URL_SUFFIX),
      ),
    ).toHaveLength(0);
  });

  it("shows the backend error, downloads nothing, and stays usable", async () => {
    stubApi({
      ok: false,
      status: 400,
      json: async () => ({
        error: "INVALID_INPUT",
        message: "فایل فصل نامعتبر است.",
      }),
    });

    const user = userEvent.setup();
    await openMerge(user);
    await fillTwoChapters(user);
    await user.click(screen.getByRole("button", { name: MERGE_SUBMIT_LABEL }));
    await user.click(screen.getByRole("button", { name: EXPORT_CONFIRM_LABEL }));

    const alert = await screen.findByRole("alert");
    expect(alert.textContent).toContain("فایل فصل نامعتبر است.");
    expect(clickSpy).not.toHaveBeenCalled();
    expect(createObjectURL).not.toHaveBeenCalled();
    // The submit control is enabled again for a retry.
    expect(
      (screen.getByRole("button", { name: MERGE_SUBMIT_LABEL }) as HTMLButtonElement)
        .disabled,
    ).toBe(false);
    // The chapters are still there.
    expect(titleInput(1).value).toBe("فصل اول");
  });

  it("shows the Persian network message when the connection fails", async () => {
    fetchMock = vi.fn(async () => {
      throw new TypeError("network down");
    });
    vi.stubGlobal("fetch", fetchMock);

    const user = userEvent.setup();
    await openMerge(user);
    await fillTwoChapters(user);
    await user.click(screen.getByRole("button", { name: MERGE_SUBMIT_LABEL }));
    await user.click(screen.getByRole("button", { name: EXPORT_CONFIRM_LABEL }));

    expect(await screen.findByText(NETWORK_ERROR_MESSAGE)).toBeTruthy();
    expect(clickSpy).not.toHaveBeenCalled();
  });

  it("dismissing the shared settings modal sends nothing", async () => {
    const user = userEvent.setup();
    await openMerge(user);
    await fillTwoChapters(user);
    await user.click(screen.getByRole("button", { name: MERGE_SUBMIT_LABEL }));

    await user.keyboard("{Escape}");

    expect(screen.queryByRole("dialog")).toBeNull();
    expect(fetchMock).not.toHaveBeenCalled();
    expect(clickSpy).not.toHaveBeenCalled();
  });
});
