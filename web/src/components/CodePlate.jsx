import { useMemo } from "react";
import { pickFile } from "../lib/diff.js";

/** 代码与勾稽栏：行号、代码、右侧勾稽标记在同一行里，滚动时不会错位。 */
export default function CodePlate({ files, activeFile, onFile, marks, target, diff }) {
  const file = useMemo(() => pickFile(files, activeFile), [files, activeFile]);

  if (!file) {
    return (
      <div className="plate">
        <div className="plate-head">
          <span className="ref">代码原文</span>
        </div>
        <div className="code" style={{ padding: 18 }}>
          <p className="ref">这段 diff 里没有可渲染的新增行。</p>
        </div>
      </div>
    );
  }

  const byLine = new Map();
  for (const m of marks) {
    if (m.file !== file.path) continue;
    if (!byLine.has(m.line)) byLine.set(m.line, []);
    byLine.get(m.line).push(m);
  }

  return (
    <div className="plate">
      <div className="plate-head">
        <span className="ref">
          {file.path || "未命名文件"} · 新增 {file.additions} / 删除 {file.deletions}
        </span>
        <span className="ref" style={{ display: "flex", gap: 6 }}>
          {files.length > 1
            ? files.map((f) => (
                <button
                  key={f.path}
                  type="button"
                  className="jump"
                  onClick={() => onFile(f.path)}
                  style={{
                    color: f.path === file.path ? "var(--ink)" : undefined,
                    borderBottomColor: f.path === file.path ? "var(--ink)" : undefined,
                  }}
                >
                  {f.path.split("/").pop()}
                </button>
              ))
            : "unified diff"}
        </span>
      </div>

      <div className="code" tabIndex={0} aria-label={`${file.path} 的代码与勾稽标记`}>
        {file.rows.map((row, i) => {
          if (row.type === "hunk") {
            return (
              <div className="code-row" data-t="hunk" key={`h${i}`}>
                <span className="no" />
                <span className="src">{row.text}</span>
                <span className="mark" />
              </div>
            );
          }
          if (row.type === "meta") {
            return (
              <div className="code-row" data-t="meta" key={`m${i}`}>
                <span className="no" />
                <span className="src">{row.text}</span>
                <span className="mark" />
              </div>
            );
          }
          const hits = row.newNo != null ? byLine.get(row.newNo) : null;
          const isTarget = target?.file === file.path && target?.line === row.newNo;
          return (
            <div
              className="code-row"
              data-t={row.type}
              data-target={isTarget ? "true" : undefined}
              key={`${row.type}-${row.newNo ?? row.oldNo}-${i}`}
            >
              <span className="no">{row.newNo ?? row.oldNo ?? ""}</span>
              <span className="src">{row.text || " "}</span>
              <span className="mark" data-sev={hits ? hits[0].severity : undefined}>
                {hits ? hits.map((h) => h.ref).join(" ") : ""}
              </span>
            </div>
          );
        })}
      </div>
    </div>
  );
}
