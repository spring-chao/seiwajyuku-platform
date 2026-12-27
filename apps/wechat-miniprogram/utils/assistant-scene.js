// Static, public page hints only. Never inspect the host's data, options or query string.
const hints = {
  "home/index": ["学长服务", "可以问我今天能签哪些场次、查本人的学习记录，或索取入塾申请码。", "现在有哪些场次可以签到？", "入塾费用多少？"],
  "credits/index": ["学分记录", "先核对学习年度和累计学分，再查看每笔记录的来源。", "我有多少学分？", "学分没有到账怎么办？"],
  "credits/detail": ["学分规则", "先看学分来源和计算规则，再回到学分记录核对入账情况。", "学分怎么算？", "我有多少学分？"],
  learning: ["我的学习", "核对当前学习周期，需要复习时可打开学习资源中心。", "我在第几个学习周期？", "我最近参加了哪些学习？"],
  history: ["参与记录", "按学习或活动类别查看，还可以指定年份问我。", "我今年的学习记录", "我参加过哪些活动？"],
  profile: ["我的成长", "可以核对班级和小组，回顾自己的学习与活动。", "我在哪个班和小组？", "我有多少学分？"],
  resources: ["学习资源", "告诉我班级、第几个月、班会或小组学习会，以及需要流程还是 PPT。", "班会和小组学习会资料下载", "学习视频在哪里看？"],
  checkin: ["活动签到", "请先核对活动和签到场次，现场按提示完成签到。", "现场怎么签到？", "签到失败怎么办？"],
  identity: ["身份绑定", "请在绑定页按提示核对本人身份，聊天里不用提供姓名或手机号。", "怎么绑定身份？", "怎么重新绑定？"],
  "identity/staff-bind": ["工作人员绑定", "请核对企微绑定请求来自本人，再在确认页操作。不是本人发起时请退出。"],
  enrollment: ["入塾申请", "核对拟加入的塾，按表单提示填写资料，阅读守则和隐私说明后再提交。", "入塾费用多少？", "入塾需要准备哪些资料？"],
  services: ["志工服务", "选择当前服务班级和对应任务，核对场次后再操作。", "现场怎么签到？", "空巴需要单独签到吗？"],
  "services/class-attendance": ["班会签到统计", "先选服务班级和统计时段，再核对班会签到情况。"],
  "services/class-arrival": ["班会到场确认", "核对班级、场次和实际到场人员后再确认。"],
  "services/konpa": ["空巴服务", "请分别核对参加意向与现场签到情况。", "空巴需要单独签到吗？"],
  "study-meeting": ["小组学习会", "先核对学习周期和参加人员，再确认召开日期与本期流程。提交前请检查参会人数。", "下载小组学习会流程", "我在第几个学习周期？"],
  "study-meeting/result": ["学习会结果", "先核对本次提交结果。如有异常，联系班级负责人核实，避免重复提交。"],
  "operations/index": ["移动运营", "先看今日待处理数量，再选择对应服务入口。", "今天还有多少待办？", "打开学长查询"],
  "operations/today-actions": ["今日行动", "先看今日待处理，选择要跟进的事项。完成后可切换到今日已完成核对。"],
  "operations/anniversary-care": ["入塾周年关怀", "核对周年提醒和关怀对象，确认祝福内容后再联系本人。"],
  "operations/member-search": ["学长查询", "在页面查询框输入姓名或手机号后四位，核对班级后再进入详情。"],
  "operations/member-detail": ["学长详情", "先核对班级、小组和入塾信息，再选择本次要办理的服务。"],
  "operations/care-record": ["记录关爱", "选择联系方式，记录必要事实。有后续安排时补充行动和跟进时间，再自行确认提交。"],
  "operations/renewal-watch": ["续费关注", "追 1 是当月续费，续 2 是下月，观 3 是第三个月。先看当月，点选学长核对状态后再记录跟进。"],
  "operations/followups": ["关怀跟进", "点选自己可记录的任务，填写客观事实和下一步行动，核对后再提交。"],
  "operations/study-meetings": ["学习会管理", "选择月份，点开学习会核对参会率和人员明细。", "下载小组学习会流程"],
  "operations/study-meeting-detail": ["学习会详情", "先核实参会明细，再按授权办理学分结算。"],
  "operations/renewal-detail": ["续费处理", "请先核对实际续费情况和所属周期，再决定是否更新状态。"],
  "operations/activities": ["活动管理", "切换月份查看活动，点开活动管理场次。具有创建权限时可点「创建活动」。"],
  "operations/activity-detail": ["活动现场", "先核对活动名称、日期和组织，再安排场次，现场按实际情况处理报名和签到。"],
  "operations/applications": ["待入塾申请", "可在查询框按姓名、申请编号或手机号后四位查询，再按状态筛选，打开详情核对。", "入塾费用多少？", "发我一下申请码"],
  "operations/application-detail": ["申请详情", "请核对申请资料、拟加入的塾与收款状态。审核和确认收款都需要本人操作。", "入塾费用多少？"],
  "operations/dashboard": ["运营驾驶舱", "切换月份后，先看授权范围，再对照各分中心在册分布。"]
};
hints.scan = hints.checkin;

function sceneFor(route) {
  const [group] = route.split("/");
  const [title, help, ...examples] = hints[route] || hints[group] || hints["home/index"];
  const ops = group === "operations";
  const prompts = ["这页怎么用？", ...examples];
  if (prompts.length < 3) prompts.push(ops ? "今天还有多少待办？" : "服务指南");
  return { title, help, prompts, ops };
}

// Keys mirror the mobile workbench. A reply may link only to an available entry.
const jobs = {
  today_actions: ["今日行动", "today-actions", /今日行动|今天.*(待办|待处理|要做|任务|要忙)|我的待办|运营待办/],
  member_search: ["学长查询", "member-search", /学长查询|查找学长|找学长/],
  enrollment: ["待入塾申请", "applications", /待入塾申请|申请审核|审核入塾|申请列表/],
  renewal_watch: ["续费关注", "renewal-watch", /续费关注|续费跟进/],
  activities: ["活动管理", "activities", /活动管理|管理活动|创建活动/],
  study_meetings: ["学习会管理", "study-meetings", /学习会管理|管理小组学习会/],
  dashboard: ["运营驾驶舱", "dashboard", /运营驾驶舱|数据概览/]
};
function pageIntent(scene, question) {
  const q = question.replace(/[\s，。？！?!]/g, "");
  if (/^(?:你)?(?:会|能|可以)?记住我(?:吗)?$|^你怎么知道我是谁/.test(q)) return "memoryHelp";
  if (!scene) return "";
  if (/^(小塾|请问|帮我|那|这里|我|现在)*(这页|这里|这个页面|这一步|当前页面|接下来|下一步|然后|这个|这儿)(我|该|要|可以|应该)*(怎么用|做什么|干什么|怎么办|怎么做|怎么填|怎么操作|如何操作|能做什么|呢|呢呀|做啥)?[啊呢呀吗]*$/.test(q)) return "pageHelp";
  if (scene.ops || /^(帮我)?(打开|查看|查询|去|进入)(运营|移动运营)|^打开(今日行动|学长查询|续费关注|活动管理|待入塾申请|学习会管理)|^我的运营待办/.test(q)) return Object.keys(jobs).find(key => jobs[key][2].test(q)) || "";
  return "";
}
async function pageAnswer(scene, intent, get, signedIn) {
  const result = { source: scene?.title || "小塾", follow: [], text: scene?.help };
  if (intent === "memoryHelp") return { ...result, text: "我通过登录身份查询你的个人服务。收起后可以接着问，离开页面会清空对话。", follow: ["我是谁？"] };
  if (intent === "pageHelp") return { ...result, follow: scene.prompts.slice(1) };
  if (!signedIn) return { ...result, text: "请先登录并确认工作人员身份。" };
  const data = await get("/api/v1/wechat/operations/workbench", true);
  if (!data.entries?.some(row => row.key === intent && row.available === true)) {
    return { ...result, text: "当前账号没有可用的对应入口，请在移动运营核对授权。" };
  }
  const [name, path] = jobs[intent];
  const {pending_action_count: todo, completed_action_count: done} = data.summary || {};
  const text = intent === "today_actions" && [todo, done].every(n => Number.isInteger(n) && n >= 0)
    ? "今天还有 " + todo + " 项待处理，已完成 " + done + " 项。" : sceneFor("operations/" + path).help;
  return { ...result, source: "移动运营", text, job: intent, action: "打开" + name };
}
function jobPath(key) {
  return Object.prototype.hasOwnProperty.call(jobs, key) ? "/pages/operations/" + jobs[key][1] : "";
}
module.exports = { sceneFor, pageIntent, pageAnswer, jobPath };
