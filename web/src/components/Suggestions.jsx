export default function Suggestions({ suggestions, refs }) {
  if (!suggestions.length) {
    return (
      <div className="empty">
        <h2>没有可选建议</h2>
        <p>模型与规则都没有额外的改进项。</p>
      </div>
    );
  }

  return (
    <div className="suggestions">
      {suggestions.map((s, i) => (
        <div className="sug" key={`${s.file}-${s.start_line}-${i}`}>
          <span className="loc">
            {refs[i]} · {s.file.split("/").pop()}:{s.start_line}
          </span>
          <span className="lvl">{s.severity}</span>
          <p>
            {s.message}
            {s.suggestion ? <span> 建议：{s.suggestion}</span> : null}
          </p>
        </div>
      ))}
    </div>
  );
}
