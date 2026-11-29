const SOURCE_TEXT = {
  llm: "模型生成",
  fallback: "代码生成（模型未启用或调用失败）",
  fallback_rejected: "代码生成（模型评语与结论冲突，已丢弃）",
};

export default function RunRecord({ report, meta, health }) {
  const stats = report.stats || {};
  const errors = (report.trace || []).filter((t) => t.kind === "error");
  const model = health?.models?.aggregate || health?.models?.security || "—";

  return (
    <>
      <dl className="record">
        <div>
          <dt>缺陷</dt>
          <dd>
            {stats.final_issues ?? report.issues.length}
            <small>
              {" "}
              · P0 {stats.p0 ?? 0} / P1 {stats.p1 ?? 0} / P2 {stats.p2 ?? 0}
            </small>
          </dd>
        </div>
        <div>
          <dt>可选建议</dt>
          <dd>{stats.suggestions ?? report.suggestions.length}</dd>
        </div>
        <div>
          <dt>原始条目 / 折叠</dt>
          <dd>
            {stats.raw_issues ?? "—"}
            <small> / {stats.deduped_issues ?? 0}</small>
          </dd>
        </div>
        <div>
          <dt>图执行步数</dt>
          <dd>{stats.steps ?? "—"}</dd>
        </div>
        <div>
          <dt>本次耗时</dt>
          <dd>
            {meta.latencyMs >= 1000
              ? `${(meta.latencyMs / 1000).toFixed(1)} s`
              : `${Math.max(1, Math.round(meta.latencyMs))} ms`}
          </dd>
        </div>
        <div>
          <dt>审查方式</dt>
          <dd>
            {meta.mode === "rules" ? "仅规则" : `模型 + 规则 · ${meta.rounds} 轮`}
          </dd>
        </div>
        <div>
          <dt>评语来源</dt>
          <dd style={{ fontSize: 11 }}>{SOURCE_TEXT[report.summary_source] || report.summary_source}</dd>
        </div>
        <div>
          <dt>模型</dt>
          <dd style={{ fontSize: 11 }}>{model}</dd>
        </div>
      </dl>

      {meta.mode === "rules" ? (
        <p className="notice">
          <b>本次只跑规则。</b>没有调用模型，召回只覆盖 10 条固定模式；模型能补的盲区（口令落日志、吞异常、取模拼接 SQL）这次都不会出现。
        </p>
      ) : null}

      {report.summary_source === "fallback_rejected" ? (
        <p className="notice">
          <b>评语已降级。</b>模型写出的评语与结论相反，护栏已丢弃它，改用代码摘要。
        </p>
      ) : null}

      {errors.length > 0 ? (
        <p className="notice">
          <b>{errors.length} 个专家降级。</b>
          {errors
            .slice(0, 3)
            .map((e) => `${e.node}：${e.detail}`)
            .join("；")}
        </p>
      ) : null}

      {meta.restored ? (
        <p className="ref" style={{ marginTop: 12 }}>
          {meta.runId
            ? `结果来自服务端存档 #${String(meta.runId).slice(0, 8)}，审查于 ${new Date(meta.at).toLocaleString("zh-CN")}。`
            : `结果恢复自 ${new Date(meta.at).toLocaleString("zh-CN")} 的那次审查（本次未入库，仅存在这台浏览器里）。`}
        </p>
      ) : null}
    </>
  );
}
