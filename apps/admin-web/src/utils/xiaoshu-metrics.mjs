import { groupActivitySessions } from "./activity-list.mjs";
import { catalogRows } from "./xiaoshu-count.mjs";

const safeCount = n => Number.isSafeInteger(n) && n >= 0;
const percent = (n, d) => (d > 0 ? ((n * 100) / d).toFixed(1) + "%" : "待核实");
const kinds = {
  renewal: /续费率|续费完成率?|续费情况|续费进度|已续|到期人数|续费多少人/,
  attendance:
    /签到率|出勤率|出席率|参会率|到课率|到场率|活动签到情况|班会出勤率?/,
  credits: /学分统计|学分汇总|总学分|学分总计|学分总览|学分总额/,
  growth:
    /学员增长|增长情况|新增(?:了)?(?:多少(?:位|名|个)?|几(?:位|名|个)?)?(?:学员|学长|入塾|人)|新入塾|入塾人数|新增人数/,
  issues: /异常分析|数据质量|运营异常|有哪些异常|数据异常|异常情况/
};
const need = {
  renewal: "renewals:read",
  attendance: "members:read",
  growth: "plans:read",
  issues: "plans:read",
  credits: "plans:credit_settlement_preview"
};
const clean = q =>
  q
    .replace(/[\s？?。！，,！]/g, "")
    .replace(
      /^(?:小塾|麻烦|能不能|能|帮我|请问|请|查一下|查询|查查|看看|看一下|查看|统计一下|我想知道|那|再看|换成|查|看)+/,
      ""
    )
    .replace(/[呢吗呀啊]+$/, "");
function period(q, date) {
  const [y, m] = date.split("-").map(Number);
  const absolute = q.match(/(\d{4})年/);
  const month = q.match(/(\d{1,2})月/);
  const delta = /上个?月/.test(q) ? -1 : /下个?月/.test(q) ? 1 : 0;
  let year = absolute ? Number(absolute[1]) : y - Number(q.includes("去年"));
  let num = month ? Number(month[1]) : m + delta;
  if (!month && num === 0) {
    year--;
    num = 12;
  }
  if (!month && num === 13) {
    year++;
    num = 1;
  }
  if (year < 2020 || year > 2100 || num < 1 || num > 12) return;
  return {
    year,
    month: num,
    ym: year + "-" + String(num).padStart(2, "0"),
    label: year + "年" + num + "月"
  };
}
function scopeText(q, kind) {
  return q
    .replace(kinds[kind], "")
    .replace(
      /\d{4}年|\d{1,2}月|本月|当月|这个月|上个?月|下个?月|今年|去年|本年|全年|当前授权范围|全部授权范围|授权范围|目前|当前|现在|整体|学员|活动|班会|分别|合计|全部|情况|怎么样|如何|是多少|多少|有几人|显示|统计|[是的为有]/g,
      ""
    );
}
function inside(row, org, units) {
  const seen = new Set();
  let id = row.study_org_unit_id || row.org_unit_id;
  while (id && !seen.has(id)) {
    if (id === org.id) return true;
    seen.add(id);
    id = units.get(id)?.parent_id;
  }
  return false;
}
const qualityLabels = {
  missing_join_date_count: "当前在册缺入塾日期",
  unscheduled_class_count: "未排班会的班级",
  unlinked_class_meeting_count: "未关联班级的班会",
  duplicate_class_node_count: "重复班级节点",
  invalid_direct_root_class_count: "异常直属班级"
};
export async function metricAnswer(input, tools, prior) {
  const q = clean(input);
  if (
    /怎么计算|怎么算|定义|什么意思|怎么提高|如何提高|提升|提高|如何改善|我个人|我的学分/.test(
      q
    )
  )
    return;
  const matches = Object.keys(kinds).filter(k => kinds[k].test(q));
  if (matches.length > 1)
    return { text: "一次查询一项指标，便于核对统计范围和时间。" };
  const follow =
    prior &&
    /^(?:那)?(?:上个?月|下个?月|本月|今年|去年|\d{1,2}月)(呢|的呢)?[？?]?$/.test(
      input
    );
  const kind = matches[0] || (follow && prior.kind);
  if (!kind) return;
  if (!tools?.can(need[kind]))
    return { text: "当前账号没有这项统计的读取权限。" };
  const date = period(q, tools.today);
  if (
    !date ||
    /季度|上周|本周|最近|近\d|今天|昨日|昨天|\d日|\d号|至|相比去年|\d{4}[-/]\d|月.*月/.test(
      q
    )
  )
    return { text: "请一次查询一个自然月，例如“本月续费率”或“上月新增学员”。" };
  const { year, month, ym, label } = date;
  const monthSpecified = /月/.test(q);
  const yearOnly = !monthSpecified && /年/.test(q);
  const detailed = tools.style === "detail";
  const meeting = follow ? prior.meeting : /班会|出勤率|到课率/.test(q);
  const overall = follow ? prior.overall : q.includes("整体");
  const named = follow && !matches.length ? prior.name : scopeText(q, kind);
  const fixedScope = /授权范围/.test(q);
  const report = (source, text, extra = "", path = "") => ({
    source: source + " · 当前授权范围",
    text:
      text + (extra && (detailed || kind === "attendance") ? "\n" + extra : ""),
    path,
    metricContext: {
      kind,
      meeting,
      overall,
      name: named,
      all: fixedScope || (!matches.length && prior?.all)
    },
    follow: kind === "credits" ? [] : ["上个月呢？", "本月呢？"]
  });
  if (kind === "credits") {
    if (named || /月|年|周|日/.test(q))
      return {
        text: "学分台账总览只提供当前授权范围的累计值。可直接问“学分统计”。"
      };
    const result = await tools.credits();
    if (
      !safeCount(result.entry_count) ||
      !/^-?\d+(\.\d+)?$/.test(String(result.total_points))
    )
      throw Error("ledger");
    return report(
      "学分台账",
      "累计 " + result.total_points + " 分，共 " + result.entry_count + " 笔。",
      "按台账累计，非个人学分或单月新增。",
      "/operations/learning-credit-settlements"
    );
  }
  if (kind === "growth" || kind === "issues") {
    if (named || yearOnly)
      return {
        text: "数据概览仅支持当前授权范围的月度统计，请问“本月新增学员”或“本月异常分析”。"
      };
    const info = await tools.brief(year, month);
    if (info.year !== year || info.month !== month) throw Error("period");
    if (kind === "growth") {
      if (!safeCount(info.new_members)) throw Error("new_members");
      return report(
        "数据概览",
        label +
          "新增入塾 " +
          info.new_members +
          " 人，按入塾日期统计，不代表净增长。",
        "",
        "/operations/data-overview"
      );
    }
    const issues = Object.entries(qualityLabels)
      .map(([key, title]) => {
        if (!safeCount(info.issues?.[key])) throw Error("quality");
        return info.issues[key] ? title + " " + info.issues[key] : "";
      })
      .filter(Boolean);
    return report(
      "数据质量",
      label +
        "排期和当前主数据核对\n" +
        (issues.join("\n") || "这五项检查未发现异常。"),
      "建议先核对组织关联，再核对排期和入塾日期。",
      "/operations/data-overview"
    );
  }
  const defaultOrg =
    !named && !fixedScope && !(follow && prior.all) && tools.defaultOrg;
  let org,
    tree,
    scope = "当前授权范围";
  if (named || defaultOrg) {
    if (!tools.can("members:read"))
      return { text: "指定组织需要学员目录的读取权限。可改问当前授权范围。" };
    const catalog = await tools.catalog();
    tree = new Map(catalog.units.map(u => [u.id, u]));
    const list = catalogRows(catalog).filter(o =>
      named ? o.names.includes(named) : o.row.id === defaultOrg
    );
    if (list.length !== 1)
      return {
        text: "无法确认唯一的授权组织，请补充上级组织和全称。未使用其他范围代替。"
      };
    org = list[0].row;
    scope = org.name;
  }
  if (kind === "renewal") {
    const data = await tools.renewals(year);
    if (data.year !== year || !Array.isArray(data.rows)) throw Error("year");
    const rows = data.rows.filter(
      r =>
        (!monthSpecified || Number(r.due_month) === month) &&
        (!org || inside(r, org, tree))
    );
    if (rows.some(r => !safeCount(Number(r.count)) || r.count == null))
      throw Error("count");
    const total = rows.reduce((s, r) => s + Number(r.count), 0);
    const n = rows.reduce(
      (s, r) => s + (r.status === "RENEWED" ? Number(r.count) : 0),
      0
    );
    return report(
      "续费运营",
      scope +
        " · " +
        (monthSpecified ? label : year + "年") +
        "\n" +
        (total
          ? "续费完成率 " +
            percent(n, total) +
            "，已续 " +
            n +
            " / 应续 " +
            total +
            " 人。"
          : "没有可核实的应续基数，暂不计算续费率。"),
      "按到期月份统计，分母为台账内全部应续人数。",
      "/operations/renewals"
    );
  }
  if (yearOnly) return { text: "班会与活动按月查询，请指定月份。" };
  const classOnly = meeting || org?.unit_type === "CLASS";
  const groups = groupActivitySessions(
    (await tools.sessions(ym)).filter(
      r =>
        r.event_date?.startsWith(ym + "-") &&
        r.event_date <= tools.today &&
        !["CANCELLED", "DELETED", "DRAFT"].includes(r.status) &&
        (!org || inside(r, org, tree)) &&
        (!classOnly || r.activity_type === "CLASS_MEETING")
    )
  );
  const lines = groups.slice(0, 6).map(g => {
    const isClass = g.activity_type === "CLASS_MEETING";
    const student = isClass && classOnly && !overall;
    const n = student ? g.overall_member_present_count : g.present_count;
    const total = g.registration_count;
    const rate = student
      ? g.overall_member_participation_rate
      : g.overall_participation_rate;
    const pct =
      Number.isFinite(rate) && safeCount(total) && total > 0
        ? rate.toFixed(1) + "%"
        : !isClass && g.session_count === 1 && safeCount(n) && safeCount(total)
          ? percent(n, total)
          : "待核实";
    const title = String(g.class_name || g.display_title || "活动")
      .replace(/\d{7,}/g, "…")
      .slice(0, 30);
    return (
      g.event_date.slice(5) +
      " " +
      title +
      " · " +
      pct +
      (safeCount(n) && safeCount(total) && total > 0
        ? "（" + n + "/" + total + "）"
        : "")
    );
  });
  return report(
    "活动与签到",
    scope +
      " · " +
      label +
      "，共 " +
      groups.length +
      " 场" +
      (groups.length > 6 ? "，列最近 6 场" : "") +
      "\n" +
      (lines.join("\n") || "未找到已到日期的匹配活动。"),
    classOnly && !overall
      ? "班会按本班学员出勤率，分母为班级人数。"
      : "班会整体参会率含本班师资。其他活动优先用平台参会率，多场次不自行相加计算。",
    "/operations/activities"
  );
}
