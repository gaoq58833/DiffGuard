import { useEffect, useMemo, useState } from "react";
import { markFalsePositive } from "../lib/api.js";
import { parseDiff } from "../lib/diff.js";
import { loadChecks, saveChecks } from "../lib/store.js";
import CodePlate from "./CodePlate.jsx";
import FindingsTable from "./FindingsTable.jsx";
import RunRecord from "./RunRecord.jsx";
import Suggestions from "./Suggestions.jsx";

const pad = (n) => String(n).padStart(2, "0");

export default function ResultSheet({ report, meta, diff, health }) {
  const files = useMemo(() => parseDiff(diff), [diff]);
  const issues = report.issues || [];
  const suggestions = report.suggestions || [];
  const refs = issues.map((_, i) => `B-${pad(i + 1)}`);
  const sugRefs = suggestions.map((_, i) => `D-${pad(i + 1)}`);
  const [selected, setSelected] = useState(null);
  const [summaryOpen, setSummaryOpen] = useState(false);
  const reportKey = meta.at || "current";
  const [checked, setChecked] = useState(() => loadChecks(reportKey));
  // 本次已经标过的误报（按 issue 下标）。服务端下次才会过滤，
  // 所以这里只做「已记住」的即时反馈，不从列表里删——删掉会让人以为报告变了。
  const [muted, setMuted] = useState(() => new Set());
  const [muteError, setMuteError] = useState(null);
  const runId = meta?.runId || null;

  useEffect(() => {
    setChecked(loadChecks(reportKey));
    setMuted(new Set());
    setMuteError(null);
  }, [reportKey]);

  async function mute(index) {
    setMuteError(null);
    try {
      await markFalsePositive(runId, index);
      setMuted((prev) => new Set(prev).add(index));
    } catch (err) {
      setMuteError(err.message || "标记失败。");
    }
  }

  function toggle(ref) {
    setChecked((prev) => {
      const next = new Set(prev);
      if (next.has(ref)) next.delete(ref);
      else next.add(ref);
      saveChecks(reportKey, next);
      return next;
    });
  }
  const summary = report.summary || "模型没有写出评语，也未生成代码摘要。";
  const longSummary = summary.length > 150;

  const marks = issues.map((issue, i) => ({
    ref: refs[i],
    file: issue.file,
    line: issue.start_line,
    severity: issue.severity,
  }));

  function focus(issue, ref) {
    setSelected({ file: issue.file, line: issue.start_line, ref });
    document.getElementById("sec-c")?.scrollIntoView({ behavior: "smooth", block: "start" });
  }

  const stats = report.stats || {};
  const fileCount = files.length;

  return (
    <div className="paper-inner">
      <div className="sheet-head">
        <h1>
          审查底稿<em>B</em>
        </h1>
        <div className="stamp-meta">
          {meta.title || "未命名 PR"} · {new Date(meta.at).toLocaleString("zh-CN")}
          <br />
          文件 {fileCount || "—"} · 新增 {files.reduce((n, f) => n + f.additions, 0)} 行 · 耗时{" "}
          {(meta.latencyMs / 1000).toFixed(1)} s
        </div>
      </div>

      <section id="sec-a" style={{ scrollMarginTop: 70 }}>
        <div className="verdict" data-verdict={report.verdict}>
          <div className="seal">
            <span className="stamp-in">{report.verdict.toUpperCase()}</span>
          </div>
          <div className="why">
            <p data-open={summaryOpen ? "true" : undefined}>{summary}</p>
            {longSummary ? (
              <button type="button" className="more" onClick={() => setSummaryOpen((v) => !v)}>
                {summaryOpen ? "收起" : "展开全文"}
              </button>
            ) : null}
            <div className="source">
              结论由代码计算，模型不参与 · 缺陷 {issues.length} / 建议 {suggestions.length}
            </div>
          </div>
          <div className="tally">
            P0 {stats.p0 ?? 0} · P1 {stats.p1 ?? 0} · P2 {stats.p2 ?? 0}
            <br />
            建议 {stats.suggestions ?? suggestions.length} · 不计入定级
            <br />
            {meta.mode === "rules" ? "仅规则" : `模型 ${meta.rounds} 轮`}
          </div>
        </div>
      </section>

      <section id="sec-b" style={{ scrollMarginTop: 70 }}>
        <div className="sec">
          <h2>
            <span className="id">B</span>缺陷明细
          </h2>
          <span className="hint">
            定级只看这一节 · 已核对 {checked.size}/{issues.length}
          </span>
        </div>
        <FindingsTable
          issues={issues}
          refs={refs}
          onFocus={focus}
          activeRef={selected?.ref}
          suppressed={stats.suppressed_llm ?? 0}
          checked={checked}
          onToggle={toggle}
          muted={muted}
          onMute={mute}
          canMute={Boolean(runId)}
          muteError={muteError}
        />
      </section>

      <section id="sec-c" style={{ scrollMarginTop: 70 }}>
        <div className="sec">
          <h2>
            <span className="id">C</span>代码与勾稽
          </h2>
          <span className="hint">右侧标记与行号对齐，点表格里的勾稽即定位</span>
        </div>
        <CodePlate
          files={files}
          diff={diff}
          activeFile={selected?.file || issues[0]?.file}
          onFile={(path) => setSelected((prev) => (prev ? { ...prev, file: path } : null))}
          marks={marks}
          target={selected}
        />
      </section>

      <section id="sec-d" style={{ scrollMarginTop: 70 }}>
        <div className="sec">
          <h2>
            <span className="id">D</span>可选建议
          </h2>
          <span className="hint">不影响合并结论</span>
        </div>
        <Suggestions suggestions={suggestions} refs={sugRefs} />
      </section>

      <section id="sec-e" style={{ scrollMarginTop: 70 }}>
        <div className="sec">
          <h2>
            <span className="id">E</span>运行记录
          </h2>
          <span className="hint">
            {meta?.runId ? `已存档 #${meta.runId.slice(0, 8)}` : "仅存本地，未入库"}
          </span>
        </div>
        <RunRecord report={report} meta={meta} health={health} />
      </section>
    </div>
  );
}
