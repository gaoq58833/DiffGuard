/**
 * unified diff 解析：只做前端渲染需要的部分。
 *
 * 行号一律用「新文件行号」，与后端 Issue.start_line 同一套编号，
 * 这样缺陷行号可以直接对应到渲染出来的代码行。
 */

const HUNK_RE = /^@@ -(\d+)(?:,\d+)? \+(\d+)(?:,\d+)? @@/;

export function parseDiff(text) {
  const files = [];
  let file = null;
  let hunk = null;
  let oldNo = 0;
  let newNo = 0;

  for (const raw of String(text).split("\n")) {
    if (raw.startsWith("diff --git")) {
      file = { path: "", rows: [], additions: 0, deletions: 0 };
      files.push(file);
      hunk = null;
      continue;
    }
    if (raw.startsWith("+++ ")) {
      if (!file) {
        file = { path: "", rows: [], additions: 0, deletions: 0 };
        files.push(file);
      }
      const path = raw.slice(4).trim().replace(/^b\//, "");
      file.path = path === "/dev/null" ? file.path : path;
      continue;
    }
    if (raw.startsWith("--- ") || raw.startsWith("index ") || raw.startsWith("new file")) {
      continue;
    }
    const m = HUNK_RE.exec(raw);
    if (m) {
      oldNo = Number(m[1]);
      newNo = Number(m[2]);
      hunk = { header: raw, rows: [] };
      if (!file) {
        file = { path: "", rows: [], additions: 0, deletions: 0 };
        files.push(file);
      }
      file.rows.push({ type: "hunk", text: raw, hunk });
      continue;
    }
    if (!file || !hunk) continue;

    const body = raw.slice(1);
    if (raw.startsWith("+")) {
      file.rows.push({ type: "add", newNo, oldNo: null, text: body });
      file.additions += 1;
      newNo += 1;
    } else if (raw.startsWith("-")) {
      file.rows.push({ type: "del", newNo: null, oldNo, text: body });
      file.deletions += 1;
      oldNo += 1;
    } else if (raw.startsWith("\\")) {
      file.rows.push({ type: "meta", text: raw });
    } else {
      file.rows.push({ type: "ctx", newNo, oldNo, text: body });
      oldNo += 1;
      newNo += 1;
    }
  }

  return files.filter((f) => f.rows.length > 0);
}

/** 缺陷所在文件：找不到同名文件时退回第一个，避免整块渲染空白。 */
export function pickFile(files, path) {
  if (!files.length) return null;
  return files.find((f) => f.path === path) || files[0];
}

/** 取某一行的新文件行号，找不到返回 null（删除行没有新行号）。 */
export function lineIndexOf(file, line) {
  if (!file) return null;
  const index = file.rows.findIndex((r) => r.newNo === line);
  return index === -1 ? null : index;
}
