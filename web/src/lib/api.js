/** 接口层：只做请求与错误归一化，任何展示文案留在组件里。 */

const TIMEOUT_MS = 120_000;

export class ReviewError extends Error {
  constructor(message, { kind = "request", status = 0 } = {}) {
    super(message);
    this.kind = kind;
    this.status = status;
  }
}

function detailToMessage(detail) {
  if (typeof detail === "string") return detail;
  if (Array.isArray(detail)) {
    return detail
      .map((item) => {
        const where = Array.isArray(item.loc) ? item.loc.slice(1).join(".") : "";
        return where ? `${where}：${item.msg}` : item.msg;
      })
      .join("；");
  }
  return "服务返回了无法识别的错误。";
}

export async function fetchHealth() {
  const res = await fetch("/health", { headers: { accept: "application/json" } });
  if (!res.ok) throw new ReviewError("无法读取服务状态。", { kind: "health", status: res.status });
  return res.json();
}

export async function runReview({ diff, title, useLlm, rounds }, signal) {
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), TIMEOUT_MS);
  if (signal) signal.addEventListener("abort", () => controller.abort(), { once: true });

  try {
    const res = await fetch("/review", {
      method: "POST",
      headers: { "content-type": "application/json" },
      body: JSON.stringify({
        diff,
        pr_title: title,
        use_llm: useLlm,
        rounds: useLlm ? rounds : 1,
      }),
      signal: controller.signal,
    });

    if (res.status === 504) {
      throw new ReviewError("审查超时：服务端在限定时间内没有跑完。可以先只跑规则，或缩小这段 diff。", {
        kind: "timeout",
        status: 504,
      });
    }
    if (!res.ok) {
      let detail = null;
      try {
        detail = (await res.json()).detail;
      } catch {
        /* 非 JSON 错误体，按状态码说话 */
      }
      throw new ReviewError(detailToMessage(detail) || `请求失败（HTTP ${res.status}）。`, {
        kind: "http",
        status: res.status,
      });
    }
    const review = await res.json();
    // 服务端把本次审查存进了业务库才会回这个头；没有就是未存档，不影响结果
    return { review, runId: res.headers.get("x-review-id") || null };
  } catch (err) {
    if (err instanceof ReviewError) throw err;
    if (err.name === "AbortError") {
      throw new ReviewError("请求被中断或等待过久，已停止。检查服务是否还在运行。", { kind: "abort" });
    }
    throw new ReviewError(
      "连不上审查服务。确认 uvicorn 已启动在 8000 端口，或开发模式下 Vite 代理是否生效。",
      { kind: "network" },
    );
  } finally {
    clearTimeout(timer);
  }
}

/** 历史列表。库没启用时返回空数组，界面不显示这一块。 */
export async function listReviews(limit = 8) {
  const res = await fetch(`/reviews?limit=${limit}`, { headers: { accept: "application/json" } });
  if (!res.ok) return [];
  const body = await res.json();
  return Array.isArray(body.items) ? body.items : [];
}

/** 取回一条存档，形状对齐前端已有的 report/meta/diff 三件套。 */
export async function loadReview(runId) {
  const res = await fetch(`/reviews/${encodeURIComponent(runId)}`, {
    headers: { accept: "application/json" },
  });
  if (res.status === 404) throw new ReviewError("这条记录已经不在了。", { kind: "http", status: 404 });
  if (!res.ok) throw new ReviewError("读不到这条记录。", { kind: "http", status: res.status });
  const body = await res.json();
  return { report: body.report, diff: body.diff || "", meta: body.meta };
}
