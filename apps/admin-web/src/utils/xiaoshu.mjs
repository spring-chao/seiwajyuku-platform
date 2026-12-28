import { countAnswer } from "./xiaoshu-count.mjs";
// Only use the permission-filtered menu tree. Do not inspect page forms or route parameters.
const guides = {
  "data-overview": [
    "数据概览|运营日程",
    "在运营日程里核对班会、课程和生日。可以直接问小塾“本周有哪些班会”。"
  ],
  "mp-entry": [
    "经营数据|经营填报",
    "选择年度计划、月份和分中心，核对目标、预计与实际值。修改前先确认填写范围。"
  ],
  reflections: [
    "优秀检视|检视集",
    "按分中心、班级和年度筛选检视，打开对应文章核对内容。"
  ],
  "learning-plan-review": [
    "三年学习计划审核",
    "逐项核对检查点和来源，确认后再提交审核。"
  ],
  "learning-credit-settlements": [
    "学分结算|学分入账",
    "按状态查看结算批次，先核对预演结果和阻塞项，再按权限处理。"
  ],
  "credit-readiness": [
    "学分上线准备",
    "核对存储和规则准备状态，变更仍需单独审批。"
  ],
  "class-learning-plans": [
    "班级学习计划",
    "查看班级健康状态，按班级核对计划绑定和当前学习进度。"
  ],
  "learning-plan-group-meetings": [
    "学习计划配置",
    "查看学习任务和课程配置，核对版本及审核状态。"
  ],
  "staff-management": [
    "专职人员|员工管理",
    "按部门和岗位筛选专职人员，任职与权限在详情中核实。"
  ],
  "volunteer-management": [
    "志工管理|志工任职",
    "按服务组织、岗位和状态核对任职，同一位学长可能有多个岗位。"
  ],
  dashboard: [
    "今日行动|待办|待处理",
    "先看「待处理」，按服务事项打开详情。处理后可在「已完成」中核对。"
  ],
  knowledge: [
    "知识库|上传资料|归档|问答审核",
    "点「上传资料」归档文件，在问答草稿中核对内容并提交审核。需要给学长下载原件时，还要单独提交下载审核。"
  ],
  members: [
    "查学长|查学员|学长查询|学员管理",
    "在学员管理里搜索，先按班级核对同名学长，再打开详情。请直接在业务页面输入查询条件。"
  ],
  "enrollment-applications": [
    "待入塾|入塾审核|审核申请|入塾申请列表",
    "筛选申请状态，打开申请核对资料、申请塾及收款情况。审核和收款请在详情内确认。"
  ],
  activities: [
    "活动管理|活动与签到|创建活动|签到管理",
    "先找到对应的活动，再按日期、组织和场次核对签到情况。"
  ],
  followups: [
    "关怀|关爱|跟进任务",
    "选择待跟进的任务，完成联系后记录必要事实与下一步安排。"
  ],
  renewals: [
    "续费运营|续费关注|续费跟进",
    "先筛选续费周期，再核对学长状态和跟进进度。"
  ],
  "study-meetings": [
    "管理学习会|学习会管理|小组学习会",
    "选择月份和班级，核实学习会的参会情况和人员明细。"
  ],
  "learning-resources": [
    "学习资源|资源中心",
    "按学习主题查找资料，核对资源适用的课程与学习周期。"
  ],
  "organization-management": [
    "班级管理|小组管理|组织管理",
    "先定位所属组织，再核对班级、小组和人员的归属。"
  ]
};
export function menuActions(nodes, permissions) {
  return nodes.flatMap(row => {
    const { meta = {}, path, children } = row;
    if (
      meta.showLink === false ||
      (meta.auths?.length && !meta.auths.some(p => permissions.includes(p)))
    )
      return [];
    if (children?.length) return menuActions(children, permissions);
    if (!/^\/operations\/[a-z-]+$/.test(path) || !meta.title) return [];
    const [alias, tip] = guides[path.split("/").pop()] || [];
    return [{ path, title: meta.title, alias, tip }];
  });
}
const normalize = q =>
  q
    .replace(/[\s，。？！?!、]/g, "")
    .replace(
      /^(?:你好|小塾|请问|请|能不能|帮我|麻烦|我想|我要|打开|去|看一下|找一下)+/,
      ""
    )
    .replace(/(?:在哪儿|在哪|在哪里|怎么进|呢|呀|吗|吧|啊)+$/, "");

export async function answer(input, actions, current, load, access, previous) {
  const q = normalize(input);
  if (!q) return { text: "可以问我入塾费用、申请码，或告诉我想找哪个功能。" };
  if (
    /电话|姓名|名单|手机|验证码|联系方式|密码|身份证|@|https?:|(?:\d[- ()]*){7}/i.test(
      input
    )
  )
    return { text: "请在相应业务页面核对个人资料，不要在对话中填写个人信息。" };
  if (
    /^(这页|这个页面|这里|接下来|下一步|现在).*(怎么|做什么|干什么|呢)/.test(q)
  )
    return {
      text:
        current?.tip ||
        "可以输入要找的功能名称，或问我入塾流程、费用和签到问题。"
    };
  const counted = await countAnswer(input, actions, access, previous);
  if (counted) return counted;
  const hit = actions.find(
    a => q.includes(a.title) || (a.alias && new RegExp(a.alias).test(q))
  );
  if (hit)
    return {
      text: hit.tip || "请进入「" + hit.title + "」核对和办理。",
      path: hit.path
    };
  const choices = actions
    .filter(a => q.length >= 2 && a.title.includes(q))
    .slice(0, 4);
  if (choices.length)
    return { text: "找到以下可用入口。", choices: choices.map(a => a.path) };
  if (/上传|审核|归档|删除|导出|管理|知识库|待办/.test(q))
    return {
      text: "没找到对应的可用菜单，请核对功能名称和账号权限。未执行任何操作。"
    };
  if (/申请码|入塾码|入塾二维码/.test(q)) {
    const code = await load("enrollment/code");
    if (
      !/^image\/(jpeg|png)$/.test(code.mime) ||
      !/^[A-Za-z0-9+/]+=*$/.test(code.image)
    )
      throw Error();
    return {
      text: "通用入塾申请码，请使用微信扫码并核对申请塾。",
      image: "data:" + code.mime + ";base64," + code.image
    };
  }
  if (
    /入塾|学费|会费|年费|续费/.test(q) &&
    /费用|多少|价格|收费|学费|会费|年费/.test(q) &&
    !/退费|退款|活动|空巴/.test(q)
  ) {
    const { options } = await load("enrollment");
    const selected = options.filter(r => q.includes(r.name.replace(/塾$/, "")));
    const lines = (selected.length ? selected : options).map(
      r =>
        r.name +
        " · " +
        (r.price && (!q.includes("续费") || r.renewal) ? r.price : "暂未公布")
    );
    return {
      text: lines.join("\n") || "暂无可核实的标准，请向拟加入的塾确认。",
      follow: ["发我申请码"]
    };
  }
  const { entries } = await load("public");
  const published = entries.filter(
    r => r.audience === "public" && r.answer && r.question
  );
  const phrases = row =>
    [row.question, ...row.aliases].map(normalize).filter(Boolean);
  const match = published.find(row => phrases(row).includes(q));
  if (match) return { text: match.answer, follow: match.follow.slice(0, 3) };
  const follow = published
    .filter(r => q.length >= 2 && phrases(r).some(s => s.includes(q)))
    .slice(0, 3)
    .map(r => r.question);
  return {
    text: follow.length
      ? "您想了解哪一项？"
      : "我还没找到准确答案。试试输入菜单名称或服务关键词。",
    follow
  };
}
