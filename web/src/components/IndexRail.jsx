export default function IndexRail({ sections, active, onJump, note, enabled }) {
  return (
    <nav className="rail" aria-label="底稿索引">
      <h2>底稿索引</h2>
      <ol>
        {sections.map((s) => (
          <li key={s.id}>
            <button
              type="button"
              aria-current={active === s.id ? "true" : undefined}
              onClick={() => onJump(s.id)}
              disabled={!enabled}
            >
              <span className="letter">{s.letter}</span>
              <span className="label">{s.label}</span>
              <span className={`count ${s.hot ? "hot" : ""}`}>{enabled ? s.count : "—"}</span>
            </button>
          </li>
        ))}
      </ol>
      {note ? <div className="note">{note}</div> : null}
    </nav>
  );
}
