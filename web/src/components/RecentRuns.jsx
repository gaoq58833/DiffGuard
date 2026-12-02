const VERDICT_TEXT = { block: "阻断", comment: "评论", pass: "放行" };
// 没跑完的三种来由分开写：用户点的停止、客户端断连、服务端超时。
// 混成一个「已取消」，排查时看不出是谁先走的。
const ABORTED_TEXT = { cancelled: "已停止", abandoned: "连接中断", timeout: "超时" };

function stamp(iso) {
  if (!iso) return "—";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return "—";
  const pad = (n) => String(n).padStart(2, "0");
  return `${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}`;
}

export default function RecentRuns({ items, onOpen, busy }) {
  if (!items.length) return null;

  return (
    <section className="recent">
      <div className="sec">
        <h2>最近审查</h2>
        <span className="hint">存在服务端 · 点开重看</span>
      </div>
      <ul>
        {items.map((run) => {
          // 老记录可能没有 status 字段，按「完成了」处理
          const aborted = run.status && run.status !== "completed";
          return (
            <li key={run.id}>
              <button type="button" onClick={() => onOpen(run.id)} disabled={busy}>
                <span className="when num">{stamp(run.at)}</span>
                <span className="what">{run.pr_title || "无标题 diff"}</span>
                <span className="tag" data-v={aborted ? run.status : run.verdict}>
                  {aborted
                    ? ABORTED_TEXT[run.status] || "未完成"
                    : VERDICT_TEXT[run.verdict] || run.verdict}
                </span>
                <span className="tally num">
                  {aborted ? "无结论" : `${run.issues} 条`}
                  {!aborted && run.p0 > 0 ? ` · P0 ${run.p0}` : ""}
                </span>
                <span className="go">打开</span>
              </button>
            </li>
          );
        })}
      </ul>
    </section>
  );
}
