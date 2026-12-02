import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import IndexRail from "./components/IndexRail.jsx";
import Intake from "./components/Intake.jsx";
import Masthead from "./components/Masthead.jsx";
import Progress from "./components/Progress.jsx";
import RecentRuns from "./components/RecentRuns.jsx";
import ResultSheet from "./components/ResultSheet.jsx";
import {
  cancelReview,
  clientTimeoutFor,
  fetchHealth,
  listReviews,
  loadReview,
  newRequestId,
  ReviewError,
  runReview,
} from "./lib/api.js";
import { parseDiff } from "./lib/diff.js";
import {
  clearLastReview,
  loadDraft,
  loadLastReview,
  saveDraft,
  saveLastReview,
} from "./lib/store.js";

const HINTS = {
  network: "确认服务已启动在 8000 端口；开发模式下检查 Vite 代理是否指向它。",
  timeout: "先切到「仅规则」看规则命中的那部分，或把 diff 缩到单个文件再跑。",
  http: "diff 需要是 unified 格式：包含 --- / +++ 与 @@ 行。",
  abort: "页面跳转或断网会打断等待。重新发起一次即可，服务端那次会被记为中断。",
};

export default function App() {
  const [health, setHealth] = useState(null);
  const [draft, setDraft] = useState({ diff: "", title: "" });
  const [mode, setMode] = useState("llm");
  const [rounds, setRounds] = useState(1);
  const [phase, setPhase] = useState("idle");
  const [report, setReport] = useState(null);
  const [meta, setMeta] = useState(null);
  const [error, setError] = useState(null);
  const [startedAt, setStartedAt] = useState(0);
  const [active, setActive] = useState("sec-a");
  const [recent, setRecent] = useState([]);
  const [opening, setOpening] = useState(false);
  const [stopping, setStopping] = useState(false);
  const [stopped, setStopped] = useState(false);
  // 等待时长跟着服务端的墙钟上限走，多留一段缓冲让它先回 504
  const [reviewTimeoutMs, setReviewTimeoutMs] = useState(() => clientTimeoutFor());
  const abortRef = useRef(null);
  const requestIdRef = useRef(null);

  // 开发态的截图夹具：dev/fixture.html 注入一次真实响应，生产构建里这段会被摇掉
  const seed = import.meta.env.DEV ? window.__DIFFGUARD_FIXTURE__ : null;

  // 首屏：读草稿与上次结果，同时探服务状态
  useEffect(() => {
    if (seed?.report) {
      setReport(seed.report);
      setMeta({ ...seed.meta, restored: false });
      setDraft({ diff: seed.diff || "", title: seed.meta?.title || "" });
      setPhase("done");
    } else {
      setDraft(loadDraft());
      const last = loadLastReview();
      if (last?.report) {
        setReport(last.report);
        setMeta({ ...last.meta, restored: true });
        setPhase("done");
        if (last.diff) setDraft({ diff: last.diff, title: last.meta?.title || "" });
      }
    }
    fetchHealth()
      .then((data) => {
        setHealth(data);
        setReviewTimeoutMs(clientTimeoutFor(data.review_timeout_seconds));
        if (!data.llm_enabled) setMode("rules");
      })
      .catch(() => setHealth({ error: true }));
    refreshRecent();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  function refreshRecent() {
    listReviews(8)
      .then(setRecent)
      .catch(() => setRecent([]));
  }

  // 草稿防抖落盘
  useEffect(() => {
    const timer = setTimeout(() => saveDraft(draft), 400);
    return () => clearTimeout(timer);
  }, [draft]);

  // 索引高亮：滚动位置决定当前分区
  useEffect(() => {
    if (phase !== "done") return;
    const ids = ["sec-a", "sec-b", "sec-c", "sec-d", "sec-e"];
    const onScroll = () => {
      let current = ids[0];
      for (const id of ids) {
        const el = document.getElementById(id);
        if (el && el.getBoundingClientRect().top <= 130) current = id;
      }
      setActive(current);
    };
    onScroll();
    window.addEventListener("scroll", onScroll, { passive: true });
    return () => window.removeEventListener("scroll", onScroll);
  }, [phase]);

  const submit = useCallback(async () => {
    if (phase === "running") return;
    const t0 = Date.now();
    setStartedAt(t0);
    setPhase("running");
    setError(null);
    setStopped(false);
    setStopping(false);
    abortRef.current?.abort();
    const controller = new AbortController();
    abortRef.current = controller;
    // 取消要按 id 找服务端那次任务，所以 id 在发请求前就定下来
    const requestId = newRequestId();
    requestIdRef.current = requestId;

    try {
      const { review, runId } = await runReview(
        {
          diff: draft.diff,
          title: draft.title,
          useLlm: mode === "llm",
          rounds,
          requestId,
          timeoutMs: reviewTimeoutMs,
        },
        controller.signal,
      );
      const nextMeta = {
        title: draft.title,
        mode,
        rounds: mode === "rules" ? 1 : rounds,
        latencyMs: Date.now() - t0,
        at: new Date().toISOString(),
        runId,
        restored: false,
      };
      setReport(review);
      setMeta(nextMeta);
      setPhase("done");
      setStopping(false);
      saveLastReview({ report: review, meta: nextMeta, diff: draft.diff });
      refreshRecent();
      window.scrollTo({ top: 0, behavior: "smooth" });
    } catch (err) {
      const kind = err instanceof ReviewError ? err.kind : "network";
      // 取消不是错误：回到录入页，草稿一个字都不动，换成正确的那份就能重发
      if (kind === "cancelled") {
        setStopped(true);
        setPhase("idle");
        setStopping(false);
        refreshRecent();
        return;
      }
      // 客户端先放弃时，浏览器不一定真的把连接关掉。补一次取消请求，
      // 免得服务端把这次审查跑到底，再存一条没人看过的报告。
      // 服务端也有断连探测兜底，这里是第二道。
      if (kind === "timeout" || kind === "abort") {
        cancelReview(requestIdRef.current).catch(() => {});
      }
      setError({ message: err.message || "审查失败。", hint: HINTS[kind] || "", status: err.status });
      setPhase("error");
      setStopping(false);
    }
  }, [draft, mode, phase, rounds, reviewTimeoutMs]);

  /** 停止一次跑到一半的审查。不 abort fetch：等 /review 自己回 409，
   *  这样「界面已停、服务端还在写」这种分叉不会出现。 */
  const stop = useCallback(async () => {
    if (phase !== "running" || stopping) return;
    setStopping(true);
    try {
      await cancelReview(requestIdRef.current);
    } catch {
      // 取消请求都发不出去，说明连接已经坏了：退回客户端 abort，至少别再等
      abortRef.current?.abort();
    }
  }, [phase, stopping]);

  const files = useMemo(() => (report ? parseDiff(draft.diff) : []), [report, draft.diff]);

  const sections = [
    { id: "sec-a", letter: "A", label: "审查结论", count: report ? 1 : 0 },
    { id: "sec-b", letter: "B", label: "缺陷明细", count: report?.issues?.length || 0, hot: (report?.issues?.length || 0) > 0 },
    { id: "sec-c", letter: "C", label: "代码与勾稽", count: files.length },
    { id: "sec-d", letter: "D", label: "可选建议", count: report?.suggestions?.length || 0 },
    { id: "sec-e", letter: "E", label: "运行记录", count: report?.stats?.steps ?? 0 },
  ];

  const railNote = report ? (
    <>
      <b>{meta?.mode === "rules" ? "仅规则" : `模型 ${meta?.rounds} 轮`}</b>
      <br />
      规则命中后模型不再重复计入；建议不进定级。
    </>
  ) : (
    <>
      还没跑过审查。
      <br />
      贴一段 diff，或点「载入示例」先看一份完整底稿。
    </>
  );

  function jump(id) {
    document.getElementById(id)?.scrollIntoView({ behavior: "smooth", block: "start" });
  }

  function startNew() {
    if (phase === "running") return;
    abortRef.current?.abort();
    setPhase("idle");
    setReport(null);
    setMeta(null);
    setError(null);
    clearLastReview();
    window.scrollTo({ top: 0 });
  }

  async function openRun(runId) {
    if (phase === "running" || opening) return;
    setOpening(true);
    try {
      const record = await loadReview(runId);
      const nextMeta = {
        title: record.meta?.pr_title || "",
        mode: record.meta?.use_llm ? "llm" : "rules",
        rounds: record.meta?.rounds || 1,
        latencyMs: record.meta?.duration_ms || 0,
        at: record.meta?.at,
        runId: record.meta?.id,
        restored: true,
      };
      setReport(record.report);
      setMeta(nextMeta);
      setDraft({ diff: record.diff || "", title: nextMeta.title });
      if (!record.report) {
        // 取消的存档只有元数据：没有结论可显示，把 diff 交给录入页让人重跑
        setMeta(null);
        setStopped(true);
        setPhase("idle");
        window.scrollTo({ top: 0 });
        return;
      }
      setPhase("done");
      saveLastReview({ report: record.report, meta: nextMeta, diff: record.diff || "" });
      window.scrollTo({ top: 0 });
    } catch (err) {
      setError({ message: err.message || "读不到这条记录。", hint: "" });
      setPhase("error");
      refreshRecent();
    } finally {
      setOpening(false);
    }
  }

  return (
    <div className="app">
      <a href="#main" className="sr-only">
        跳到正文
      </a>

      <Masthead
        prTitle={meta?.title || draft.title}
        health={health}
        mode={mode}
        onMode={setMode}
        rounds={rounds}
        onRounds={setRounds}
        onNew={phase === "done" || phase === "error" ? startNew : submit}
        running={phase === "running"}
        hasResult={phase === "done"}
      />

      <div className="desk">
        <IndexRail
          sections={sections}
          active={active}
          onJump={jump}
          note={railNote}
          enabled={phase === "done"}
        />

        <main className="paper" id="main">
          {phase === "done" && report ? (
            <ResultSheet report={report} meta={meta} diff={draft.diff} health={health} />
          ) : (
            <div className="paper-inner">
              <div className="sheet-head">
                <h1>
                  发起审查<em>A</em>
                </h1>
                <div className="stamp-meta">
                  输入 diff → 六节点链路 → 一份底稿
                  <br />
                  {health?.llm_enabled ? "模型可用" : health ? "仅规则可用" : "读取服务状态"}
                </div>
              </div>

              {phase === "running" ? (
                <Progress
                  startedAt={startedAt}
                  rounds={rounds}
                  mode={mode}
                  onStop={stop}
                  stopping={stopping}
                  timeoutMs={reviewTimeoutMs}
                />
              ) : null}

              {stopped && phase !== "running" ? (
                <p className="notice" role="status">
                  这次审查已停止，没有结论。输入框里的 diff 一个字没动，
                  换成正确的那份再发起。
                </p>
              ) : null}

              {phase === "error" && error ? (
                <section className="error" role="alert">
                  <h2>{error.status === 422 ? "输入需要调整" : "这次审查没有跑完"}</h2>
                  <p>{error.message}</p>
                  {error.hint ? <p className="hint">{error.hint}</p> : null}
                </section>
              ) : null}

              <Intake
                diff={draft.diff}
                title={draft.title}
                onDiff={(diff) => setDraft((d) => ({ ...d, diff }))}
                onTitle={(title) => setDraft((d) => ({ ...d, title }))}
                onSubmit={submit}
                disabled={phase === "running"}
                llmNote={
                  mode === "rules"
                    ? "不调用模型 · 毫秒级"
                    : rounds === 3
                      ? "3 轮并行 · token 三倍"
                      : "单轮 · 约 7 秒"
                }
              />

              {!health?.llm_enabled && health ? (
                <p className="notice" style={{ borderColor: "var(--rule-strong)", color: "var(--muted)", background: "transparent" }}>
                  服务端没有配置 <b>DASHSCOPE_API_KEY</b>，所以只有规则链路可用。要跑模型，在仓库根目录的
                  <code> .env </code>里填上 key 后重启服务。
                </p>
              ) : null}

              <RecentRuns items={recent} onOpen={openRun} busy={opening || phase === "running"} />

              <section>
                <div className="sec">
                  <h2>这份底稿怎么读</h2>
                  <span className="hint">审完即按 A–E 五节排</span>
                </div>
                <dl className="legend-list">
                  <div>
                    <dt>A 审查结论</dt>
                    <dd>pass / comment / block 三档之一，由代码按 P0–P2 计算；模型只写评语，不改定级。</dd>
                  </div>
                  <div>
                    <dt>B 缺陷明细</dt>
                    <dd>P0–P2，逐条给位置、等级与改法。最左的勾稽标记可跳回对应代码行。</dd>
                  </div>
                  <div>
                    <dt>C 代码与勾稽</dt>
                    <dd>diff 原文，右侧标记与行号纵向对齐，用来核对模型引用的到底是不是这行代码。</dd>
                  </div>
                  <div>
                    <dt>D 可选建议</dt>
                    <dd>P3，命名、注释、可读性一类。不影响能否合并，也不计入定级。</dd>
                  </div>
                  <div>
                    <dt>E 运行记录</dt>
                    <dd>耗时、模型、折叠条数，以及降级与超时的如实说明。</dd>
                  </div>
                </dl>
              </section>
            </div>
          )}
        </main>
      </div>
    </div>
  );
}
