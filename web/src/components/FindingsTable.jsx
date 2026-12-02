function Tick({ checked }) {
  return checked ? (
    <svg width="13" height="13" viewBox="0 0 13 13" aria-hidden="true" focusable="false">
      <path
        d="M2 6.8 L5 9.7 L11 2.9"
        fill="none"
        stroke="currentColor"
        strokeWidth="1.7"
        strokeLinecap="round"
        strokeLinejoin="round"
      />
    </svg>
  ) : (
    <span className="box" aria-hidden="true" />
  );
}

export default function FindingsTable({
  issues,
  refs,
  onFocus,
  activeRef,
  suppressed,
  checked,
  onToggle,
  muted,
  onMute,
  canMute,
  muteError,
}) {
  if (!issues.length) {
    return (
      <div className="empty">
        <h2>没有 P0–P2 缺陷</h2>
        <p>规则与模型都没有报出需要阻断或必须修改的问题。下方建议仍可参考，它们不影响能否合并。</p>
      </div>
    );
  }

  return (
    <>
      <table className="findings">
        <caption>
          共 {issues.length} 条，按严重度排序。点勾稽列表示已核对，点「查看原文」跳到对应代码行。
        </caption>
        <thead>
          <tr>
            <th scope="col" style={{ width: 52 }}>
              勾稽
            </th>
            <th scope="col" style={{ width: 104 }}>
              底稿行
            </th>
            <th scope="col" style={{ width: 56 }}>
              等级
            </th>
            <th scope="col">明细与改法</th>
            <th scope="col" style={{ width: 96 }}>
              来源
            </th>
          </tr>
        </thead>
        <tbody>
          {issues.map((issue, i) => {
            const ref = refs[i];
            const active = activeRef === ref;
            const isChecked = checked.has(ref);
            const isMuted = muted ? muted.has(i) : false;
            return (
              <tr
                key={`${issue.file}-${issue.start_line}-${issue.rule_id}-${i}`}
                data-active={active ? "true" : undefined}
                data-muted={isMuted ? "true" : undefined}
                style={{ "--i": i }}
              >
                <td className="tick">
                  <button
                    type="button"
                    aria-pressed={isChecked}
                    aria-label={`标记 ${ref}（${issue.file} 第 ${issue.start_line} 行）为已核对`}
                    onClick={() => onToggle(ref)}
                  >
                    <Tick checked={isChecked} />
                  </button>
                </td>
                <td className="ref-cell">
                  <b>{ref}</b> · {issue.start_line}
                  <div style={{ fontSize: 10, color: "var(--muted)", marginTop: 2 }}>
                    {issue.file.split("/").pop()}
                  </div>
                </td>
                <td className="lvl" data-s={issue.severity}>
                  {issue.severity}
                </td>
                <td className="what">
                  <b>{issue.message}</b>
                  {issue.suggestion ? <span className="fix">改法：{issue.suggestion}</span> : null}
                  <button type="button" className="jump inline-jump" onClick={() => onFocus(issue, ref)}>
                    查看原文
                  </button>
                  <button
                    type="button"
                    className="jump"
                    style={{ marginLeft: 10 }}
                    onClick={() => onMute?.(i)}
                    disabled={!canMute || isMuted}
                    title={
                      isMuted
                        ? "已记住：下次同类命中不再报"
                        : canMute
                          ? "判定为误报：下次同一处代码上的同一规则不再报"
                          : "这条结果没有入库，标不了误报"
                    }
                  >
                    {isMuted ? "已记为误报" : "标为误报"}
                  </button>
                </td>
                <td className="src-col">
                  <span className="src-kind">{issue.source === "llm" ? "模型" : "规则"}</span>
                  <span className="src-cat">{issue.category}</span>
                  <button type="button" className="jump desk-jump" onClick={() => onFocus(issue, ref)}>
                    查看原文
                  </button>
                </td>
              </tr>
            );
          })}
        </tbody>
      </table>
      {suppressed > 0 ? (
        <p className="ref" style={{ marginTop: 8 }}>
          另有 {suppressed} 条模型发现落在规则已命中的同一行，未重复计入。
        </p>
      ) : null}
      {muteError ? (
        <p className="ref" style={{ marginTop: 8 }} role="status">
          标记误报失败：{muteError}
        </p>
      ) : null}
    </>
  );
}
