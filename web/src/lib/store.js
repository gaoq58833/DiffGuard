const STORE_RESULT = "diffguard:last";
const STORE_DRAFT = "diffguard:draft";
const MAX_STORE = 60_000;

function read(key) {
  try {
    const raw = localStorage.getItem(key);
    return raw ? JSON.parse(raw) : null;
  } catch {
    return null;
  }
}

function write(key, value) {
  try {
    localStorage.setItem(key, JSON.stringify(value));
    return true;
  } catch {
    return false;
  }
}

/** 最近一次审查：后端不存历史，界面刷新后靠这里恢复。 */
export function loadLastReview() {
  const saved = read(STORE_RESULT);
  if (!saved || !saved.report) return null;
  return saved;
}

export function saveLastReview(payload) {
  if (JSON.stringify(payload).length > MAX_STORE * 2) return false;
  return write(STORE_RESULT, payload);
}

export function clearLastReview() {
  try {
    localStorage.removeItem(STORE_RESULT);
  } catch {
    /* 隐私模式下不可写，忽略 */
  }
}

export function loadDraft() {
  const saved = read(STORE_DRAFT);
  if (!saved) return { diff: "", title: "" };
  return { diff: saved.diff || "", title: saved.title || "" };
}

export function saveDraft({ diff, title }) {
  if (diff.length > MAX_STORE) return false;
  return write(STORE_DRAFT, { diff, title });
}

const STORE_CHECKS = "diffguard:checks";

/** 勾稽标记按“底稿时间戳”归档：换了报告就换一组标记。 */
export function loadChecks(reportKey) {
  const all = read(STORE_CHECKS) || {};
  return new Set(all[reportKey] || []);
}

export function saveChecks(reportKey, checked) {
  const all = read(STORE_CHECKS) || {};
  all[reportKey] = [...checked];
  return write(STORE_CHECKS, all);
}
