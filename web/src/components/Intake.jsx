import { useRef, useState } from "react";
import { MAX_DIFF_BYTES, looksLikeDiff, readDiffFile } from "../lib/decode.js";
import { SAMPLE_DIFF, SAMPLE_TITLE } from "../lib/sample.js";

const ARCHIVE_RE = /\.(zip|rar|7z|tar|gz|tgz|bz2|xz|jar)$/i;

function utf8Bytes(text) {
  return new TextEncoder().encode(text).length;
}

export default function Intake({ diff, title, onDiff, onTitle, onSubmit, disabled, llmNote }) {
  const [over, setOver] = useState(false);
  const [localError, setLocalError] = useState("");
  const [loadedName, setLoadedName] = useState("");
  const fileRef = useRef(null);

  async function readFile(file) {
    if (!file) return;
    if (ARCHIVE_RE.test(file.name)) {
      setLocalError(
        `「${file.name}」是压缩包。这里只读文本，不解压——先在仓库里 git diff > changes.patch，再把那个文件拖进来。`
      );
      return;
    }
    try {
      const { text, error } = await readDiffFile(file);
      if (error) {
        setLocalError(error);
        return;
      }
      // 当场说清选错了：正确性由服务端解析兜底，这里只是省掉一次往返
      if (!looksLikeDiff(text)) {
        setLocalError(
          `「${file.name}」里找不到 diff --git / --- +++ / @@ 这些行，看着是源码文件本身。换成 git diff 的输出再试。`
        );
        return;
      }
      onDiff(text);
      setLoadedName(file.name);
      setLocalError("");
    } catch {
      setLocalError("读取文件失败，试试直接粘贴内容。");
    }
  }

  function drop(event) {
    event.preventDefault();
    setOver(false);
    const items = Array.from(event.dataTransfer.items ?? []);
    const files = Array.from(event.dataTransfer.files ?? []);

    // 文件夹不是 diff 的来源：diff 永远是一个文件（git diff > changes.patch）
    const isDir = items.some((item) => {
      const entry = item.webkitGetAsEntry?.();
      return entry ? entry.isDirectory : false;
    });
    if (isDir) {
      setLocalError(
        "拖进来的是文件夹。这里只收单个 diff 文件：在仓库里 git diff > changes.patch，再拖那个文件进来。"
      );
      return;
    }
    if (files.length > 1) {
      setLocalError(
        `一次只收一个文件（拖进来 ${files.length} 个）。要审多处改动，就先把它们合成一份 diff。`
      );
      return;
    }
    readFile(files[0]);
  }

  function submit(event) {
    event.preventDefault();
    if (!diff.trim()) {
      setLocalError("先粘一段 diff，或载入示例。");
      return;
    }
    // 粘贴绕过了选文件那一道，这里补上；服务端还会再判一次
    const size = utf8Bytes(diff);
    if (size > MAX_DIFF_BYTES) {
      setLocalError(
        `内容有 ${size.toLocaleString("en-US")} 字节（约 ${(size / 1_000_000).toFixed(1)} MB），超过 1 MB 上限。只挑要审的文件：git diff -- app/db.py。`
      );
      return;
    }
    setLocalError("");
    onSubmit();
  }

  return (
    <form className="intake" onSubmit={submit}>
      <div className="field">
        <label htmlFor="pr-title">PR 标题</label>
        <div className="body">
          <input
            id="pr-title"
            type="text"
            value={title}
            onChange={(e) => onTitle(e.target.value)}
            placeholder="可选，例如 feat: 按 uid 查询用户"
            maxLength={200}
            disabled={disabled}
          />
        </div>
      </div>

      <div className="field">
        <label htmlFor="diff-input">Unified diff</label>
        <div className="body">
          <div
            className="drop"
            data-over={over}
            onDragOver={(e) => {
              e.preventDefault();
              setOver(true);
            }}
            onDragLeave={() => setOver(false)}
            onDrop={drop}
          >
            <textarea
              id="diff-input"
              value={diff}
              onChange={(e) => {
                onDiff(e.target.value);
                setLoadedName("");
              }}
              placeholder={"粘贴 git diff 输出，或把 .patch 文件拖进来\n\ndiff --git a/app/db.py b/app/db.py\n--- a/app/db.py\n+++ b/app/db.py\n@@ -1,3 +1,9 @@"}
              spellCheck={false}
              disabled={disabled}
              aria-describedby="diff-hint"
            />
          </div>
          <p className="hint" id="diff-hint">
            {diff.trim()
              ? `${loadedName ? `${loadedName} · ` : ""}已载入 ${diff.split("\n").length} 行，约 ${(diff.length / 1024).toFixed(1)} KB。`
              : "要的是 git diff 的输出（含 @@ 行），不是源码文件；只挑要审的那一段，越短越快。"}
            {localError ? <span style={{ color: "var(--pencil)" }}> {localError}</span> : null}
          </p>
        </div>
      </div>

      <div className="intake-foot">
        <button
          type="button"
          className="ghost"
          title="选择 .patch / .diff / .txt 文件，内容填进上面的 diff 输入框"
          onClick={() => fileRef.current?.click()}
          disabled={disabled}
        >
          选文件
        </button>
        <input
          ref={fileRef}
          type="file"
          accept=".patch,.diff,text/plain"
          hidden
          onChange={(e) => readFile(e.target.files?.[0])}
        />
        <button
          type="button"
          className="ghost"
          onClick={() => {
            onDiff(SAMPLE_DIFF);
            onTitle(SAMPLE_TITLE);
            setLoadedName("");
            setLocalError("");
          }}
          disabled={disabled}
        >
          载入示例 diff
        </button>
        <span className="grow" />
        <span className="cost">{llmNote}</span>
        <button type="submit" className="primary" disabled={disabled}>
          发起审查
        </button>
      </div>
    </form>
  );
}
