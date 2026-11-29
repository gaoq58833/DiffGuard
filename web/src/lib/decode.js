/**
 * 把用户选中的文件解码成 diff 文本。
 *
 * 浏览器 FileReader.readAsText 默认按 UTF-8 解释，但 Windows PowerShell 5.1 的
 * `git diff > changes.patch` 写的是 UTF-16LE，读出来会变成夹满 NUL 的乱码，
 * 最后表现为「这不是 unified diff」——文件本身没错，是解码错。
 * 这里按 BOM 与 NUL 分布判断真实编码，再做解码。
 */

function looksLikeUtf16Le(bytes) {
  // 无 BOM 的 UTF-16LE：ASCII 字符每隔一字节就是 0x00
  const probe = Math.min(bytes.length, 400);
  if (probe < 8) return false;
  let zeros = 0;
  for (let i = 1; i < probe; i += 2) {
    if (bytes[i] === 0) zeros += 1;
  }
  return zeros > probe / 4;
}

export function decodeDiffBuffer(buffer) {
  const bytes = new Uint8Array(buffer);

  if (bytes.length >= 2 && bytes[0] === 0xff && bytes[1] === 0xfe) {
    return new TextDecoder("utf-16le").decode(bytes.subarray(2));
  }
  if (bytes.length >= 2 && bytes[0] === 0xfe && bytes[1] === 0xff) {
    return new TextDecoder("utf-16be").decode(bytes.subarray(2));
  }
  if (looksLikeUtf16Le(bytes)) {
    return new TextDecoder("utf-16le").decode(bytes);
  }
  // TextDecoder 默认会吃掉 UTF-8 BOM，正是想要的行为
  return new TextDecoder("utf-8").decode(bytes);
}

/**
 * 粗判一段文本是不是 unified diff。
 *
 * 只看内容，不看后缀：后缀是用户的说法，把源码文件改名成 changes.patch
 * 一样能骗过去，而真正要拦的是「解析出 0 个文件 → 0 缺陷 → 通过」这种错法。
 * 所以这里只做选中文件时的即时提示，正确性仍以服务端解析为准（/review 会回 422）。
 */
export function looksLikeDiff(text) {
  if (typeof text !== "string" || !text.trim()) return false;
  if (/^diff --git /m.test(text)) return true;
  if (/^@@ -\d+(?:,\d+)? \+\d+(?:,\d+)? @@/m.test(text)) return true;
  return /^--- /m.test(text) && /^\+\+\+ /m.test(text);
}

/** 与服务端 MAX_DIFF_BYTES 同一个数：前端先拦，服务端才是裁决。 */
export const MAX_DIFF_BYTES = 1_000_000;

/** 超限提示与服务端 413 的 detail 一字不差，同一个限制不应有两种说法。 */
export const TOO_LARGE_HINT =
  "这份 diff 超过 1 MB 上限（1,000,000 字节）。请您只挑要审的文件再发：git diff -- app/db.py > changes.patch，或分几次审查。整仓 diff 塞进来，模型也只能看前几个文件，结论不可信。";

/** 读文件并解码；超过上限直接拒绝，避免把整仓 diff 灌进上下文。 */
export async function readDiffFile(file, limit = MAX_DIFF_BYTES) {
  if (!file) return { text: "", error: "" };
  if (file.size > limit) {
    return { text: "", error: TOO_LARGE_HINT };
  }
  const buffer = await file.arrayBuffer();
  const text = decodeDiffBuffer(buffer);
  if (!text.trim()) {
    return { text: "", error: `「${file.name}」是空文件，检查一下生成命令是不是在仓库目录里跑的。` };
  }
  return { text, error: "" };
}
