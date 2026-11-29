export default function Masthead({
  prTitle,
  health,
  mode,
  onMode,
  rounds,
  onRounds,
  onNew,
  running,
  hasResult,
}) {
  const llmAvailable = Boolean(health?.llm_enabled);
  const healthState = !health ? "loading" : health.error ? "down" : llmAvailable ? "ok" : "warn";
  const healthText =
    healthState === "loading"
      ? "读取服务状态"
      : healthState === "down"
        ? "服务不可达"
        : llmAvailable
          ? `${health.models?.security || "模型已就绪"}`
          : "未配置 Key · 仅规则";

  return (
    <header className="masthead">
      <div className="brand">
        DiffGuard
        <small>审查工作底稿</small>
      </div>
      {prTitle ? <div className="pr">{prTitle}</div> : null}
      <div className="grow" />

      <span className={`health ${healthState === "ok" ? "" : healthState}`}>
        <span className="dot" aria-hidden="true" />
        {healthText}
      </span>

      <div className="seg" role="group" aria-label="审查方式">
        <button
          type="button"
          aria-pressed={mode === "llm"}
          onClick={() => onMode("llm")}
          disabled={!llmAvailable || running}
          title={llmAvailable ? "规则 + 模型并集" : "服务端未配置 API Key，只能跑规则"}
        >
          模型 + 规则
        </button>
        <button
          type="button"
          aria-pressed={mode === "rules"}
          onClick={() => onMode("rules")}
          disabled={running}
        >
          仅规则
        </button>
      </div>

      <div className="seg" role="group" aria-label="模型轮次">
        {[1, 3].map((n) => (
          <button
            key={n}
            type="button"
            aria-pressed={rounds === n}
            onClick={() => onRounds(n)}
            disabled={mode === "rules" || running}
            title={n === 3 ? "三轮并行后投票，只提稳定性，token 三倍" : "单轮"}
          >
            {n} 轮
          </button>
        ))}
      </div>

      <button type="button" className="primary" onClick={onNew} disabled={running}>
        {running ? "审查中…" : hasResult ? "新审查" : "开始审查"}
      </button>
    </header>
  );
}
