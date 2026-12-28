export const dayWords =
  /今天|今日|明天|明日|后天|昨天|昨日|本周|这周|下周|本月|这个月|下个月|下月|上月|上个月|未来7天|未来七天|\d{1,2}月\d{1,2}[日号]/;
export function dates(today, when) {
  // today comes from chinaDate(). Use UTC solely for arithmetic on civil dates.
  const d = new Date(today + "T00:00:00Z");
  const iso = date => date.toISOString().slice(0, 10);
  const add = n => {
    d.setUTCDate(d.getUTCDate() + n);
    return iso(d);
  };
  const md = when.match(/^(\d+)月(\d+)[日号]$/);
  if (md) {
    d.setUTCMonth(Number(md[1]) - 1, Number(md[2]));
    if (
      d.getUTCFullYear() !== Number(today.slice(0, 4)) ||
      d.getUTCMonth() + 1 !== Number(md[1]) ||
      d.getUTCDate() !== Number(md[2])
    )
      return;
  } else if (when.endsWith("周") || when.startsWith("未来")) {
    const offset = when.startsWith("未来")
      ? 0
      : (when === "下周" ? 7 : 0) - ((d.getUTCDay() + 6) % 7);
    return [add(offset), add(6)];
  } else if (when.endsWith("月")) {
    d.setUTCMonth(
      d.getUTCMonth() +
        Number(when.startsWith("下")) -
        Number(when.startsWith("上")),
      1
    );
    const start = iso(d);
    d.setUTCMonth(d.getUTCMonth() + 1, 0);
    return [start, iso(d)];
  } else add({ 明天: 1, 明日: 1, 后天: 2, 昨天: -1, 昨日: -1 }[when] || 0);
  return [iso(d), iso(d)];
}
