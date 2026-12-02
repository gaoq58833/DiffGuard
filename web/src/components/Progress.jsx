import { useEffect, useState } from "react";

const NODES = ["解析 diff", "静态初筛", "派发专家", "汇总定级"];

export default function Progress({ startedAt, rounds, mode, onStop, stopping, timeoutMs }) {
  const [now, setNow] = useState(Date.now());

  useEffect(() => {
    const timer = setInterval(() => setNow(Date.now()), 200);
    return () => clearInterval(timer);
  }, []);

  const elapsed = Math.max(0, (now - startedAt) / 1000);
  const expected = mode === "rules" ? 0.6 : rounds === 3 ? 12 : 8;
  const width = Math.min(92, (elapsed / expected) * 100);

  return (
    <section className="progress" aria-live="polite">
      <div className="stamp">正在审查</div>
      <div className="elapsed">
        {elapsed.toFixed(1)}
        <span className="ref" style={{ marginLeft: 6 }}>
          s
        </span>
      </div>
      <div className="track" aria-hidden="true">
        <i style={{ width: `${width}%` }} />
      </div>
      <ol>
        {NODES.map((n) => (
          <li key={n}>{n}</li>
        ))}
      </ol>
      <p className="ref" style={{ marginTop: 12 }}>
        {mode === "rules"
          ? "只跑规则，通常不到 1 秒"
          : `${rounds} 轮并行 · 单轮约 7 s · 三轮 token 三倍、耗时近似不变`}
      </p>
      <div className="progress-foot">
        <button type="button" className="ghost" onClick={onStop} disabled={stopping}>
          {stopping ? "正在停止…" : "停止这次审查"}
        </button>
        <span className="ref">
          停的是这次审查，输入框里的 diff 不动
          {timeoutMs ? ` · 超过 ${Math.round(timeoutMs / 1000)} 秒未完成会自动停止` : ""}
        </span>
      </div>
    </section>
  );
}
