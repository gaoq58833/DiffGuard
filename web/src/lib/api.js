/** 接口层：只做请求与错误归一化，任何展示文案留在组件里。 */

/** 服务端默认 300 秒；客户端一律比它多等一会儿。
 *
 *  客户端先放弃的话，用户永远看不到服务端的 504，只会看到一条「连不上」，
 *  而服务端那件任务还在跑、还在烧 token。所以等待时长以 /health 报的
 *  review_timeout_seconds 为准，再加一段缓冲。
 */
const FALLBACK_TIMEOUT_MS = 315_000;
const TIMEOUT_GRACE_MS = 15_000;

export function clientTimeoutFor(serverSeconds) {
  const seconds = Number(serverSeconds);
  if (!Number.isFinite(seconds) || seconds <= 0) return FALLBACK_TIMEOUT_MS;
  return Math.round(seconds * 1000) + TIMEOUT_GRACE_MS;
}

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

export async function runReview(
  { diff, title, useLlm, rounds, requestId, timeoutMs = FALLBACK_TIMEOUT_MS },
  signal,
) {
  const controller = new AbortController();
  let gaveUp = false;
  const timer = setTimeout(() => {
    gaveUp = true;
    controller.abort();
  }, timeoutMs);
  if (signal) signal.addEventListener("abort", () => controller.abort(), { once: true });

  try {
    const res = await fetch("/review", {
      method: "POST",
      headers: {
        "content-type": "application/json",
        // 服务端靠它把这次任务登记下来，取消时按同一个 id 找
        ...(requestId ? { "x-review-request": requestId } : {}),
      },
      body: JSON.stringify({
        diff,
        pr_title: title,
        use_llm: useLlm,
        rounds: useLlm ? rounds : 1,
      }),
      signal: controller.signal,
    });

    if (res.status === 409) {
      throw new ReviewError("这次审查已被取消，没有结论。", { kind: "cancelled", status: 409 });
    }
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
      if (gaveUp) {
        throw new ReviewError(
          `本地等待已超过 ${Math.round(timeoutMs / 1000)} 秒，不再等这次响应。` +
            "服务端可能仍在跑：刷新后到「最近审查」看它是完成了还是被记为中断。",
          { kind: "timeout" },
        );
      }
      throw new ReviewError("等待被打断：页面跳转或网络断开了这次请求。", { kind: "abort" });
    }
    throw new ReviewError(
      "连不上审查服务。确认 uvicorn 已启动在 8000 端口，或开发模式下 Vite 代理是否生效。",
      { kind: "network" },
    );
  } finally {
    clearTimeout(timer);
  }
}

/** 生成 32 位十六进制的请求 id。
 *
 *  crypto.randomUUID 只在安全上下文（https / localhost）里存在，
 *  用 http 访问内网 IP 时它是 undefined，所以留一条 getRandomValues 的退路。
 */
export function newRequestId() {
  if (typeof crypto !== "undefined" && typeof crypto.randomUUID === "function") {
    return crypto.randomUUID().replace(/-/g, "");
  }
  const bytes = new Uint8Array(16);
  crypto.getRandomValues(bytes);
  return Array.from(bytes, (b) => b.toString(16).padStart(2, "0")).join("");
}

/** 请求服务端停止某次审查。
 *
 * 刻意不 abort 那个 /review 请求：一个请求对应一个响应，
 * 取消是否生效以 /review 回来的 409 为准，不在客户端猜测。
 * 返回 false 表示服务端说「已经跑完了」或「没有这个 id」。
 */
export async function cancelReview(requestId) {
  if (!requestId) return false;
  const res = await fetch(`/review/${encodeURIComponent(requestId)}/cancel`, {
    method: "POST",
    headers: { accept: "application/json" },
  });
  if (!res.ok) throw new ReviewError("取消请求没有送达服务端。", { kind: "network", status: res.status });
  const body = await res.json();
  return Boolean(body.cancelled);
}

/** 把某次审查的第 index 条缺陷记为误报。
 *
 *  按 index 定位而不是传规则名与行号：位置字段由服务端从存档里取，
 *  客户端伪造不了。下次同类命中（同规则 + 同文件 + 同一行代码）不再报。
 */
export async function markFalsePositive(runId, index, note = "") {
  if (!runId) {
    throw new ReviewError("这条结果没有入库，标不了误报。重新发起一次审查即可。", {
      kind: "http",
    });
  }
  const res = await fetch(
    `/reviews/${encodeURIComponent(runId)}/issues/${index}/false-positive`,
    {
      method: "POST",
      headers: { "content-type": "application/json", accept: "application/json" },
      body: JSON.stringify({ note }),
    },
  );
  if (!res.ok) {
    let detail = null;
    try {
      detail = (await res.json()).detail;
    } catch {
      /* 非 JSON 错误体，按状态码说话 */
    }
    throw new ReviewError(detailToMessage(detail) || `标记失败（HTTP ${res.status}）。`, {
      kind: "http",
      status: res.status,
    });
  }
  return res.json();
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
