import { catalogRows } from "./xiaoshu-count.mjs";
import { dates, dayWords } from "./xiaoshu-dates.mjs";
import { groupActivitySessions } from "./activity-list.mjs";

// Only these read operations may be selected. Never construct an API path from user text.
const definitions = [
  [
    "today",
    "dashboard",
    "org:read",
    "今天有什么待办",
    /待办|今日行动|今天.*要做什么|今天.*要跟进|今天.*要联系|今天.*要关怀|今天.*做什么|今天.*任务|今天.*还有什么事|今天.*忙什么|行动总览|今天完成了多少|今日完成|今天.*逾期/
  ],
  [
    "tasks",
    "followups",
    "followups:manage",
    "还有多少关怀任务",
    /关怀任务|关爱任务|跟进任务|关怀跟进|多少.*待跟进|待跟进.*多少/
  ],
  [
    "renewal",
    "renewals",
    "renewals:read",
    "今天续费待办",
    /续费.*(?:待办|逾期|跟进|需支持|待处理)|逾期.*续费|今天.*续费.*提醒/
  ],
  [
    "enroll",
    "enrollment-applications",
    "enrollment:read",
    "待审核的入塾申请有多少",
    /入塾申请|待入塾|入塾.*(?:审核|待收款|待缴费)|待审核.*入塾/
  ],
  [
    "activity",
    "activities",
    "members:read",
    "今天有哪些活动",
    /活动|签到人数|多少人签到|签到.*多少人|多少人参加|多少人报名/
  ],
  [
    "calendar",
    "data-overview",
    "plans:read",
    "本周有哪些班会",
    /班会|课程|日程|排期|哪些课|什么课|安排了什么课/
  ],
  [
    "meetings",
    "study-meetings",
    "plans:read",
    "本月小组学习会提交情况",
    /小组学习会|学习会.*(?:提交|核实|场|记录)/
  ],
  [
    "resources",
    "learning-resources",
    "plans:read",
    "第一年第一个月学什么",
    /学习资源|学习资料|第.{1,4}年.*(?:学什么|主题|资料)/
  ],
  [
    "reflections",
    "reflections",
    "plans:credit_activity_fact_manage",
    "优秀检视有多少篇",
    /优秀检视|检视集/
  ],
  [
    "settle",
    "learning-credit-settlements",
    "plans:credit_settlement_manage",
    "学分结算有多少待审批",
    /学分结算|学分.*待审批|结算批次/
  ],
  [
    "report",
    "mp-entry",
    "plans:read",
    "本月经营数据填报情况",
    /经营数据|经营指标|MP填报/i
  ],
  [
    "knowledge",
    "knowledge",
    "knowledge:edit",
    "知识库有多少待审核",
    /知识库|问答.*待审|待审.*问答/
  ],
  [
    "files",
    "knowledge",
    "knowledge:edit",
    "归档文件有多少",
    /归档文件|文件归档|下载审核|资料.*待审核/
  ],
  [
    "staff",
    "staff-management",
    ["staff:manage", "iam:manage"],
    "在岗专职人员有多少",
    /专职|在岗员工/
  ],
  [
    "volunteer",
    "volunteer-management",
    "members:detail_view",
    "在任志工有多少人",
    /志工|志愿者任职/
  ],
  [
    "org",
    "organization-management",
    "org:manage",
    "有多少个班级和小组",
    /多少个?班(?:级)?|几个班|多少个?小组|几个小组|班级和小组|班级数量|小组数量/
  ],
  [
    "health",
    "class-learning-plans",
    "plans:period_write",
    "班级学习计划健康情况",
    /班级学习计划|学习计划健康/
  ],
  [
    "review",
    "learning-plan-review",
    "plans:credit_rules_manage",
    "三年学习计划审核进度",
    /三年学习计划|学习计划审核/
  ],
  [
    "config",
    "learning-plan-group-meetings",
    "plans:credit_rules_manage",
    "学习计划配置情况",
    /学习计划配置|学习会配置/
  ],
  [
    "ready",
    "credit-readiness",
    "plans:production_rule_reconciliation_apply",
    "学分上线准备情况",
    /学分上线准备/
  ]
];
const items = definitions.map(([id, page, permissions, example, pattern]) => ({
  id,
  path: "/operations/" + page,
  permissions: [permissions].flat(),
  example,
  pattern
}));
const byId = Object.fromEntries(items.map(i => [i.id, i]));
const sections = {
  行动和学员: ["today", "tasks", "renewal", "enroll"],
  活动和学习: [
    "activity",
    "calendar",
    "meetings",
    "resources",
    "reflections",
    "settle"
  ],
  组织和数据: ["org", "staff", "volunteer", "report", "knowledge", "files"],
  计划和配置: ["health", "review", "config", "ready"]
};
const can = (item, actions, tools) =>
  tools &&
  actions.some(a => a.path === item.path) &&
  item.permissions.some(tools.can) &&
  (!["health", "review", "config"].includes(item.id) ||
    tools.can("plans:read"));
export function businessQuestions(actions, tools, page) {
  return items
    .filter(i => (!page || page === i.path) && can(i, actions, tools))
    .map(i => i.example);
}
function directory(q, actions, tools) {
  const all =
    q === "查业务" ||
    q === "业务查询" ||
    q === "你能查什么" ||
    q === "你能做什么";
  if (!all && !Object.hasOwn(sections, q)) return;
  const visible = ids => ids.filter(id => can(byId[id], actions, tools));
  const groups = Object.keys(sections).filter(
    group => visible(sections[group]).length
  );
  const follow = all
    ? groups
    : visible(sections[q]).map(id => byId[id].example);
  if (all && tools) follow.push("运营统计");
  if (!follow.length) return { text: "请使用有相应菜单和读取权限的运营账号。" };
  return {
    source: "业务查询",
    text: all
      ? "想查哪一类？选一个分类看可直接提问的例子。"
      : "点问题就能查询。小塾只读数据，办理业务请到对应页面确认。",
    follow: all ? follow : [...follow, "查业务"]
  };
}
const count = n => {
  if (!Number.isSafeInteger(n) || n < 0) throw Error("count");
  return n;
};
const clean = s =>
  String(s || "")
    .replace(/[\r\n\t]/g, " ")
    .replace(/(?:\d[\s-]*){7,}/g, "…")
    .slice(0, 52);
function compact(q) {
  return q
    .replace(/[\s,，。？?！!]/g, "")
    .replace(
      /^(?:请问|小塾|你好|请|能否|能不能|麻烦|帮我|告诉我|我想知道|我想|看一下|看下|看看|查一下|查查|查下|查询|统计一下|统计|那|换成|再查|再看)+/,
      ""
    )
    .replace(/[呀呢吗吧]+$/, "");
}
const nums = [
  "零",
  "一",
  "二",
  "三",
  "四",
  "五",
  "六",
  "七",
  "八",
  "九",
  "十",
  "十一",
  "十二"
];
const num = s => Number(s) || nums.indexOf(s);

function parse(input, previous) {
  const q = compact(input);
  const when = q.match(dayWords)?.[0];
  if (previous && byId[previous.id]) {
    if (["下一页", "上一页", "还有哪些"].includes(q))
      return {
        ...previous,
        page: Math.max(0, previous.page + (q === "上一页" ? -1 : 1))
      };
    if (when && (q === when || q === when + "的"))
      return { ...previous, when, page: 0 };
    if (
      previous.scoped &&
      /^(?:那|换成)|呢[？?]?$/.test(input) &&
      /^(?:[\u3400-\u9fffA-Za-z0-9]{1,22}(?:分中心|班)|当前授权范围)$/.test(q)
    )
      return {
        ...previous,
        location: q === "当前授权范围" ? "" : q,
        orgId: undefined,
        all: q === "当前授权范围",
        page: 0
      };
  }
  if (
    /怎么|如何|打开|在哪里|入口|在哪|流程|为什么|定义|多少分|费用|多少钱|申请码|报名码|收费|学费|举例|是什么|资料下载|上传|下载文件|签到率|出勤率|参会率|出席率|续费率|学分统计|在册.*人|流失|活动复盘|活动策划/.test(
      q
    )
  )
    return;
  if (
    /删除|创建|新建|新增|修改|分配|办理|通过审核|审核通过|驳回|批准|发给|发送|导出|撤销|转正|任命|关闭|提交申请|入账操作|生成|执行|调整/.test(
      q
    )
  )
    return;
  const resource = q.match(
    /第?([一二三123])年第?([一二三四五六七八九十\d]{1,2})个?月/
  );
  const item =
    resource && /主题|学习|学什么|资源|资料/.test(q)
      ? byId.resources
      : [
          "renewal",
          "files",
          "config",
          "meetings",
          "resources",
          "health",
          "review",
          "settle",
          "enroll",
          "tasks",
          "report",
          "org",
          "activity",
          "calendar",
          "today",
          "knowledge",
          "staff",
          "volunteer",
          "reflections",
          "ready"
        ]
          .map(id => byId[id])
          .find(i => i.pattern.test(q));
  if (!item) return;
  if (
    !resource &&
    !when &&
    !/哪些|谁|什么|多少|几位|几名|几人|几个|几场|几条|几篇|有没有|还有|数量|人数|总数|安排|情况|进度|待办|待处理|汇总|逾期|未排|有啥|是否|几份|几笔|统计|总览|何时|什么时候|清单/.test(
      q
    )
  )
    return;
  if (!resource && item.id === "resources") return { id: item.id, help: true };
  if (resource && item.id === "resources")
    return { id: item.id, year: num(resource[1]), month: num(resource[2]) };
  const id = item.id;
  const scoped = ["calendar", "meetings", "activity", "org"].includes(id);
  const monthly = ["meetings", "report"].includes(id);
  const dated = (scoped && id !== "org") || monthly || id === "enroll";
  const rest = q
    .replace(when || "", "")
    .replace(
      /当前授权范围|全部授权范围|目前|现在|当前|全部|共有|在岗|在任|在职|今日|本期/g,
      ""
    );
  let location =
    rest.match(
      /^([A-Za-z0-9\u3400-\u9fff]{1,20}?(?:分中心|指导团|班(?!会|级)))/
    )?.[1] || "";
  // A name before the subject must resolve against the authorized catalog.
  const prefix = rest
    .slice(0, Math.max(0, rest.search(item.pattern)))
    .replace(
      /一共|总共|哪些|哪个|什么|有几|多少|几场|几条|几篇|几位|几名|几个|几人|有没有|有啥|还有|已提交|待核实|安排|这次|所有|全体|需要|在职|今天|完成|待审|待处理|已经|没有排|没排|未排|报名|是否|目前|学员|班级|待收款|在任|专职人员|多少家|待确认|入塾|待缴费|新提交|[过都有的共人位个场]/g,
      ""
    );
  if (
    !location &&
    prefix.length >= 2 &&
    [
      "activity",
      "calendar",
      "meetings",
      "org",
      "staff",
      "volunteer",
      "enroll",
      "report"
    ].includes(id)
  )
    location = prefix;
  const unsupported =
    /昨晚|明晚|上周|下星期|上星期|本季度|今年|去年|全年|季度|最近|过去|近\d|\d{4}年|个人|我负责|我的|已离职|离职|免职|已停用|未签到|缺席|未报名|未提交|未参加|不含|排除|只有|只看|对比|同比|环比|排名|哪几位|是谁|都有谁/.test(
      q
    ) ||
    dayWords.test(q.replace(when || "", "")) ||
    /\d+[月日号天周]|[一二三四五六七八九十]月|下个星期/.test(rest) ||
    /分中心|指导团|[\u3400-\u9fff]班(?!级|会)|小组的|塾(?!申请|审核|收款|缴费)/.test(
      rest.replace(location, "").replace(/入塾/g, "")
    ) ||
    Boolean(location && !scoped) ||
    Boolean(
      when &&
      !dated &&
      (!["today", "renewal"].includes(id) || !["今天", "今日"].includes(when))
    ) ||
    (id === "report" && when && !when.endsWith("月"));
  const category = /未排|没排|没有排/.test(q)
    ? "unscheduled"
    : /班会/.test(q)
      ? "classes"
      : /课程|什么课|哪些课/.test(q)
        ? "courses"
        : "all";
  return {
    id,
    when:
      when ||
      (id === "enroll"
        ? ""
        : monthly || category === "unscheduled"
          ? "本月"
          : "今天"),
    location,
    scoped,
    all: /授权范围/.test(q),
    category,
    page: 0,
    help: unsupported,
    attendance: /签到|报名|参加/.test(q)
  };
}

async function summary(r, tools) {
  const { id } = r;
  const read = tools.business;
  if (id === "resources") {
    if (r.month < 1 || r.month > 12 || r.year < 1 || r.year > 3)
      return "请指定第一至第三学年和第 1 至 12 个月。";
    const d = await read.resources(r.year, r.month);
    return (
      "第" +
      r.year +
      "年 · 第" +
      r.month +
      "个月\n班会 · " +
      (clean(d.classTopic) || "未列出主题") +
      "\n小组学习会 · " +
      (clean(d.groupTopic) || "未列出主题") +
      "\n班会资源 " +
      d.classQrs.length +
      " 项，小组资源 " +
      d.groupQrs.length +
      " 项。"
    );
  }
  if (id === "report") {
    if (!r.when.endsWith("月")) return "经营数据按月汇总，请指定月份。";
    const [date] = dates(tools.today, r.when);
    const d = await read.report(+date.slice(0, 4), +date.slice(5, 7));
    return (
      date.slice(0, 7) +
      (d.version === null
        ? " 未找到年度计划。"
        : " · 年度计划第 " +
          count(d.version) +
          " 版\n涉及 " +
          count(d.organizations) +
          " 个组织，" +
          count(d.total) +
          " 项指标值中有 " +
          count(d.missing) +
          " 项为空。")
    );
  }
  const range = id === "enroll" && r.when ? dates(tools.today, r.when) : [];
  if (!range) return "日期无效，请核对日期。";
  const d = await read[id](...range);
  switch (id) {
    case "today":
      if (d.day !== tools.today) throw Error("day");
      return (
        "今日待办 " +
        count(d.action_total) +
        " 项，涉及 " +
        count(d.people_total) +
        " 人。\n今日需处理 " +
        count(d.today_people_count) +
        " 人，逾期 " +
        count(d.overdue_people_count) +
        " 人。\n今天已完成 " +
        count(d.completed_action_count) +
        " 项，涉及 " +
        count(d.completed_people_count) +
        " 人。"
      );
    case "tasks":
      return (
        "未关闭 " +
        (count(d.OPEN) + count(d.IN_PROGRESS)) +
        " 项关怀任务。\n待开始 " +
        d.OPEN +
        " 项，进行中 " +
        d.IN_PROGRESS +
        " 项，已关闭 " +
        count(d.CLOSED) +
        " 项。"
      );
    case "renewal":
      if (d.day !== tools.today) throw Error("day");
      return (
        "今日续费待办 " +
        count(d.total) +
        " 条。\n今日约定跟进 " +
        count(d.today_count) +
        " 条，逾期 " +
        count(d.overdue_count) +
        " 条，需支持 " +
        count(d.support_needed_count) +
        " 条，缺下一步安排 " +
        count(d.next_step_missing_count) +
        " 条。各项可能重叠。"
      );
    case "enroll":
      return (
        (range.length
          ? range[0] +
            (range[1] === range[0] ? "" : " 至 " + range[1]) +
            " 创建的"
          : "") +
        "入塾申请共 " +
        count(d.TOTAL) +
        " 份，当前待审核 " +
        count(d.PENDING_REVIEW) +
        " 份。\n待收款 " +
        count(d.PENDING_PAYMENT) +
        " 份，待分配中心 " +
        count(d.PENDING_CENTER) +
        " 份，待正式入塾 " +
        count(d.PENDING_ENROLLMENT) +
        " 份。"
      );
    case "volunteer":
      return (
        "在任志工 " +
        count(d.members) +
        " 人，共 " +
        count(d.positions) +
        " 条有效任职。兼任多个岗位按一人统计。"
      );
    case "staff":
      return "启用中的专职人员账号 " + count(d.active) + " 个。";
    case "review":
      return (
        "三年学习计划" +
        (d.status === "CONFIRMED" ? "已确认" : "待确认") +
        "。已确认 " +
        count(d.confirmed_checkpoint_count) +
        " / " +
        count(d.required_checkpoint_count) +
        " 个检查点。"
      );
    case "config":
      return (
        "小组学习会配置共 " +
        count(d.task_count) +
        " 项任务，" +
        (d.review_status === "CONFIRMED" ? "已确认" : "待确认") +
        "。"
      );
    case "health":
      return (
        "已检查 " +
        d.classes.length +
        " 个班级。就绪 " +
        d.classes.filter(c => c.status === "READY").length +
        " 个，受阻 " +
        d.classes.filter(c => c.status === "BLOCKED").length +
        " 个，不适用 " +
        d.classes.filter(c => c.status === "NOT_APPLICABLE").length +
        " 个。"
      );
    case "knowledge":
      return (
        "可见问答 " +
        d.items.length +
        " 条，其中待审核 " +
        d.items.filter(a => a.status === "pending").length +
        " 条，草稿 " +
        d.items.filter(a => a.status === "draft").length +
        " 条。"
      );
    case "files":
      return (
        "可见归档文件 " +
        d.length +
        " 件，其中已发布下载 " +
        d.filter(a => a.share_status === "published").length +
        " 件，待审核下载 " +
        d.filter(a => a.share_status === "pending").length +
        " 件。"
      );
    case "reflections":
      return "优秀检视集共 " + count(d.total) + " 篇。";
    case "ready":
      return (
        "学分存储" +
        (d.storage_ready ? "已就绪" : "尚未就绪") +
        "，正式结算准备" +
        (d.formal_ready ? "已就绪" : "尚未就绪") +
        "，阻塞项 " +
        d.blockers.length +
        " 项。未执行变更。"
      );
    case "settle":
      return d.storage_available
        ? "共 " +
            count(d.total_count) +
            " 个学分结算批次，待审批 " +
            count(d.status_counts.PENDING_APPROVAL) +
            " 个，已入账 " +
            count(d.status_counts.POSTED) +
            " 个，部分失败 " +
            count(d.status_counts.PARTIAL_FAILED) +
            " 个。"
        : "学分结算存储暂不可用。";
  }
  throw Error("unsupported");
}

function belongs(tree, root, id) {
  const seen = new Set();
  while (id && !seen.has(id)) {
    if (id === root) return true;
    seen.add(id);
    id = tree.get(id)?.parent_id;
  }
  return false;
}
async function scopedAnswer(r, tools) {
  const { id, when, category, location } = r;
  let org, tree, orgData;
  if (id === "org") orgData = await tools.business.org();
  const useDefault =
    id === "activity" ||
    id === "meetings" ||
    (id === "calendar" && ["classes", "unscheduled"].includes(category));
  if (!location && !r.orgId && !r.all && useDefault) {
    r.orgId = (await tools.memory()).read().org;
    r.all = !r.orgId;
  }
  if (location || r.orgId) {
    if (!orgData && !tools.can("members:read"))
      return { text: "指定组织需要学员目录权限。" };
    const catalog = orgData || (await tools.catalog());
    const options = catalogRows(catalog).filter(i =>
      r.orgId ? i.row.id === r.orgId : i.names.includes(location)
    );
    if (options.length !== 1)
      return {
        text: "不能唯一确定这个组织。请核对分中心或班级的全称，没有扩大查询范围。"
      };
    org = options[0].row;
    r.orgId = org.id;
    r.location = options[0].label;
    tree = new Map(catalog.units.map(u => [u.id, u]));
  }
  const within = id => !org || belongs(tree, org.id, id);
  if (id === "org") {
    const active = orgData.units.filter(u => u.is_active && within(u.id));
    return {
      text:
        "已启用班级 " +
        active.filter(u => u.unit_type === "CLASS").length +
        " 个，小组 " +
        active.filter(u => u.unit_type === "GROUP").length +
        " 个。"
    };
  }
  const range = dates(tools.today, when);
  if (!range) return { text: "日期无效，请核对月日。" };
  const [start, end] = range;
  const datesLabel = start + (end === start ? "" : " 至 " + end);
  const follow = when.endsWith("月")
    ? ["上个月呢？", "本月呢？"]
    : ["明天呢？", "本周呢？"];
  if (id === "meetings") {
    if (org && !["CLASS", "REGIONAL_CENTER"].includes(org.unit_type))
      return { text: "学习会仅支持按分中心或班级查询。" };
    const d = await tools.business.meetings(start, end, org);
    return {
      text:
        datesLabel +
        "\n已提交小组学习会记录 " +
        (d.more ? "超过 " : "") +
        count(d.count) +
        " 条，" +
        (d.more ? "优先列出的前 100 条中" : "其中") +
        "待核实 " +
        count(d.pending) +
        " 条。",
      follow
    };
  }
  const lines = [];
  if (id === "activity") {
    const events = groupActivitySessions(
      (await tools.business.events(start, end)).filter(
        a =>
          a.event_date >= start &&
          a.event_date <= end &&
          !["CANCELLED", "DELETED", "DRAFT", "INACTIVE"].includes(a.status) &&
          within(a.study_org_unit_id || a.org_unit_id)
      )
    );
    for (const a of events) {
      let text = clean(a.display_title || a.title) || "未命名活动";
      if (r.attendance) {
        const figures =
          a.activity_type === "CLASS_MEETING" || a.session_count === 1;
        text += !figures
          ? " · 多场次，请分场核实"
          : " · 签到 " +
            count(a.present_count) +
            " 人" +
            (a.registration_count == null
              ? ""
              : "，报名或应到 " + count(a.registration_count) + " 人");
      }
      lines.push({ day: a.event_date, text });
    }
  } else {
    if (category === "unscheduled" && !when.endsWith("月"))
      return { text: "未排班会按月查看。", follow: ["本月哪些班级未排班会"] };
    if (org && category !== "classes" && category !== "unscheduled")
      return { text: "按组织查日程时，请指定班会，或通过活动与签到查看活动。" };
    for (const period of new Set([start.slice(0, 7), end.slice(0, 7)])) {
      const d = await tools.business.calendar(
        +period.slice(0, 4),
        +period.slice(5)
      );
      if (d.period !== period) throw Error("month");
      if (category !== "courses") {
        for (const row of d.class_meeting_schedule) {
          if (
            !within(row.class_org_unit_id) &&
            !within(row.class_owner_org_unit_id)
          )
            continue;
          const label = clean(row.class_name || row.title);
          if (category === "unscheduled") {
            if (row.status === "UNSCHEDULED")
              lines.push({ day: "", text: label });
          } else if (row.event_date >= start && row.event_date <= end)
            lines.push({
              day: row.event_date,
              text:
                label + " · " + (row.status === "PLANNED" ? "计划班会" : "班会")
            });
        }
      }
      if (category === "all" || category === "courses") {
        for (const row of [
          ...d.courses,
          ...(category === "all" ? d.activities : [])
        ])
          if (row.event_date >= start && row.event_date <= end)
            lines.push({ day: row.event_date, text: clean(row.title) });
      }
    }
  }
  lines.sort((a, b) => a.day.localeCompare(b.day));
  const page = Math.min(r.page, Math.max(0, Math.ceil(lines.length / 5) - 1));
  r.page = page;
  if (page > 0) follow.unshift("上一页");
  if ((page + 1) * 5 < lines.length) follow.unshift("下一页");
  const title =
    id === "activity"
      ? "活动"
      : {
          classes: "班会排期",
          courses: "课程",
          unscheduled: "未排班会的班级",
          all: "日程"
        }[category];
  const header =
    datesLabel +
    "\n" +
    (lines.length
      ? title +
        "共 " +
        lines.length +
        " 项" +
        (lines.length > 5
          ? "，第 " + (page + 1) + " / " + Math.ceil(lines.length / 5) + " 页"
          : "") +
        "。"
      : "未查到" + title + "。");
  return {
    text: [
      header,
      ...lines
        .slice(page * 5, page * 5 + 5)
        .map(l => (l.day && start !== end ? l.day.slice(5) + " " : "") + l.text)
    ].join("\n"),
    follow
  };
}
export async function businessAnswer(
  input,
  { actions = [], tools, previous, current }
) {
  const q = compact(input);
  const menu = directory(q, actions, tools);
  if (menu) return menu;
  if (/^这页能查什么|^当前页面能查什么/.test(q) && current && tools) {
    const follow = businessQuestions(actions, tools, current.path);
    return {
      text: current.tip || "可以在当前页面核对业务。",
      follow: follow.length ? follow : ["查业务"]
    };
  }
  const query = parse(input, previous?.businessContext);
  if (!query) return;
  const item = byId[query.id];
  if (!can(item, actions, tools))
    return { text: "当前账号没有这项业务的菜单或读取权限。" };
  const action = actions.find(a => a.path === item.path);
  const base = {
    path: item.path,
    source: action.title + " · " + (query.location || "当前授权范围")
  };
  if (query.help)
    return {
      path: item.path,
      text: "这项查询暂不支持所给条件。可以试试下面的问法，或打开业务页面核对。",
      follow: [item.example]
    };
  try {
    const result = query.scoped
      ? await scopedAnswer(query, tools)
      : { text: await summary(query, tools) };
    if (query.location) base.source = action.title + " · " + query.location;
    if (query.id === "enroll") result.follow = ["今天呢？", "本月呢？"];
    if (query.id === "report") result.follow = ["上个月呢？", "本月呢？"];
    return {
      ...base,
      ...result,
      businessContext:
        result.follow &&
        (query.scoped || query.id === "report" || query.id === "enroll")
          ? query
          : undefined
    };
  } catch {
    return {
      path: item.path,
      text: "暂时无法核实「" + action.title + "」的数据，请检查权限或稍后重试。"
    };
  }
}
