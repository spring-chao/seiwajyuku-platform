// Recognize explicit operator requests before navigation, search or model routing.
export function operationRequest(text, pending) {
  const q = text.trim();
  if (/^(确认办理|取消办理|确认|取消)$/.test(q) && pending)
    return {
      text: q.startsWith("确认") ? "确认办理" : "取消办理",
      proof: pending.proof,
      code: pending.code
    };
  if (
    /^(自动初审入塾申请|办理帮助|测试通知)$/.test(q) ||
    /调到|调整到|转到|调至|转入|调整为|改到|(?:跟进|回访)(?:时间)?改为|(?:点|:\d\d|：\d\d)\s*(?:回访|跟进)|(?:创建|安排)(?:回访|跟进)任务|记录.*(?:接通|改约)/.test(
      q
    )
  )
    return { text: q };
  return null;
}
