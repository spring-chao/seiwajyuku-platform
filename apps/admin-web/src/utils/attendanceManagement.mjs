import { attendanceGroupLabel } from "./attendanceImportParser.mjs";
export {
  activityTypeLabel,
  activitySessionLabel,
  activityDisplayTitle
} from "./business-labels.mjs";

export const activityTypes = [
  ["course", "课程"],
  ["class_meeting", "班级学习会"],
  ["group_meeting", "小组学习会"],
  ["national_report", "全国报告会"],
  ["center_quarterly_report", "分中心季度报告会"],
  ["staff_training", "班主任辅导员培训会"],
  ["board_meeting", "理事会"],
  ["study_tour", "游学"],
  ["other", "其他"]
];
export const lifecycleLabels = {
  DRAFT: "草稿",
  CONFIRMED: "已确认",
  CANCELLED: "已取消"
};
export const sessionLabels = {
  MORNING: "上午",
  AFTERNOON: "下午",
  KONPA: "晚上空巴"
};
export const checkinLabels = {
  upcoming: "尚未开放",
  open: "签到开放",
  closed: "已关闭",
  ended: "已结束",
  draft: "草稿",
  cancelled: "已取消"
};

/** ID selection is explicit. Never infer organization membership from names. */
export function rosterSelection(option, scope = "class") {
  if (!option?.id) throw new Error("请选择可信组织名单");
  const classId =
    scope === "group"
      ? option.parent_id || option.class_org_unit_id
      : option.id;
  if (!classId) throw new Error("小组缺少可信班级组织 ID，请先修正组织关系");
  return {
    scope,
    org_unit_id: option.id,
    class_org_unit_id: classId,
    group_org_unit_id: scope === "group" ? option.id : "",
    center: option.center || option.center_name || "",
    center_name: option.center || option.center_name || "",
    class_name:
      option.class_name || (scope === "class" ? option.name : "") || "",
    group_name: scope === "group" ? option.group_name || option.name || "" : ""
  };
}

/** Format stored UTC timestamps in the platform's operating timezone. */
export function chinaLocalDateTime(value) {
  if (!value) return "";
  const date = new Date(value);
  if (!Number.isFinite(date.getTime())) return "";
  const parts = new Intl.DateTimeFormat("en-CA", {
    timeZone: "Asia/Shanghai",
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
    hourCycle: "h23"
  }).formatToParts(date);
  const get = type => parts.find(part => part.type === type)?.value;
  return `${get("year")}-${get("month")}-${get("day")}T${get("hour")}:${get("minute")}`;
}

export function canMaintainRegistration(event) {
  return Boolean(
    event &&
    event.lifecycle_status !== "CANCELLED" &&
    ["upcoming", "open"].includes(event.checkin_status)
  );
}

export function canConfirmManually(event) {
  return Boolean(
    event &&
    event.lifecycle_status === "CONFIRMED" &&
    event.checkin_status === "open"
  );
}

/** Follow organization IDs only; names and display paths are not membership. */
export function scopedRosterOptions(options, organizations, regionId) {
  if (!regionId) return [];
  const parents = new Map(
    [...organizations, ...options].map(item => [
      String(item.id),
      item.parent_id
    ])
  );
  return options.filter(option => {
    let id = String(option.id);
    const visited = new Set();
    while (id && !visited.has(id)) {
      if (id === String(regionId)) return true;
      visited.add(id);
      id = String(parents.get(id) || "");
    }
    return false;
  });
}

export function manualCheckinReason(event, row, busy = false, now = Date.now()) {
  if (busy) return "正在处理操作，请稍候";
  if (row?.checked === true || row?.checked_at)
    return "已签到，保留原有签到记录";
  if (row?.is_team)
    return "团队名额需先核对实际参加人，不能直接将报名联系人记为到场";
  if (!event) return "请先选择签到场次";
  if (event.lifecycle_status === "CANCELLED") return "活动已取消，无法人工签到";
  if (event.lifecycle_status !== "CONFIRMED")
    return "请先确认活动，再进行人工签到";
  if (event.activity_type === "class_meeting" && event.session_code === "KONPA")
    return "请通过空巴名单核实出席";
  const cutoff = Date.parse(event.checkin_end_at || "");
  const scheduledEnd = Date.parse(event.scheduled_end_at || "");
  const end = Number.isFinite(scheduledEnd) ? Math.max(cutoff, scheduledEnd) : cutoff;
  if (now > cutoff) {
    return now <= end + 30 * 86400000 ? "" : "已超过场次结束后30天的人工签到期限";
  }
  if (event.checkin_status === "open") return "";
  return `当前场次${checkinLabels[event.checkin_status] || "未开放"}，无法人工签到`;
}

export function attendanceEventEnded(sessions, now = Date.now()) {
  return sessions.length > 0 && sessions.every(session => {
    if (session.lifecycle_status === "CANCELLED") return true;
    const end = Date.parse(session.scheduled_end_at || session.checkin_end_at || "");
    return Number.isFinite(end) ? now >= end : session.checkin_status === "ended";
  });
}

export function compareAttendanceGroups(left, right) {
  const collator = attendanceGroupCollator;
  const order = name => {
    const label = String(name || "").trim();
    const match = label.match(/^(?:第\s*)?(\d+|[一二三四五六七八九十两]+)\s*(?:小组|组)/);
    if (!match) return !label || ["—", "未分组", "待分组"].includes(label)
      ? Number.MAX_SAFE_INTEGER : Number.MAX_SAFE_INTEGER - 1;
    if (/^\d+$/.test(match[1])) return Number(match[1]);
    const digit = value => value ? "一二三四五六七八九".indexOf(value.replace("两", "二")) + 1 : 0;
    const [tens, units] = match[1].split("十");
    return units === undefined ? digit(tens) : (digit(tens) || 1) * 10 + digit(units);
  };
  return order(left) - order(right) || collator.compare(left || "", right || "");
}

const attendanceGroupCollator = new Intl.Collator("zh-CN", { numeric: true });

export function filterAttendanceRows(rows, filter, keyword = "") {
  const text = keyword.trim().toLowerCase();
  return (rows || []).filter(row => {
    const checked =
      row.checked === true ||
      Boolean(row.checked_at) ||
      row.sign_status === "已签到";
    const matches =
      filter === "all" ||
      (filter === "checked" && checked) ||
      (filter === "pending" &&
        !checked &&
        !["late", "leave"].includes(row.attendance_status)) ||
      (filter === "late" && row.attendance_status === "late") ||
      (filter === "leave" && row.attendance_status === "leave") ||
      (filter === "cross" && row.attendance_role === "CROSS_CLASS_MEMBER") ||
      (filter === "team" &&
        Boolean(
          row.is_team ||
          row.team_id ||
          (row.actual_attendee_name &&
            row.registered_name &&
            row.actual_attendee_name !== row.registered_name)
        ));
    return (
      matches &&
      (!text ||
        [
          row.name,
          row.registered_name,
          row.registered_display_name,
          row.actual_attendee_name,
          row.class_name,
          row.home_class_name,
          row.center,
          row.company
        ].some(value =>
          String(value || "")
            .toLowerCase()
            .includes(text)
        ))
    );
  });
}

/** Build display-only export cells. Contact fields are already masked by the API. */
export function attendanceExportRows(rows, activityType) {
  const classMeeting =
    String(activityType || "").toLowerCase() === "class_meeting";
  return [
    [
      "实际到场姓名",
      "原报名姓名",
      "联系方式（脱敏）",
      "公司",
      "分中心",
      "班级",
      classMeeting ? "小组" : "现场分组",
      ...(classMeeting ? ["班会小组参会率"] : []),
      "签到身份",
      "原班级",
      "桌号",
      "签到状态",
      "签到时间"
    ],
    ...(rows || []).map(row => [
      row.actual_attendee_name || row.name || "",
      row.registered_display_name || row.registered_name || row.name || "",
      row.phone_masked || row.phone || "",
      row.company || "",
      row.center || "",
      row.class_name || "",
      attendanceGroupLabel(row, activityType),
      ...(classMeeting
        ? [
            typeof row.class_group_participation_rate === "number"
              ? row.class_group_participation_rate
              : "—"
          ]
        : []),
      row.attendance_role_label || row.attendance_role || "",
      row.home_class_name || "",
      row.dinner_table_num ?? "",
      row.sign_status || row.attendance_status_label || "",
      row.sign_time || row.checked_at || ""
    ])
  ];
}

export function attendanceSummaryRows(stats = {}) {
  return [
    ["统计项", "数值"],
    ["本班应到 / 报名", stats.home_class_total ?? stats.total ?? "—"],
    ["本班已到 / 已签到", stats.home_class_checked ?? stats.checked ?? "—"],
    ["外班实际到场", stats.cross_class_checked ?? "—"],
    ["来宾实际到场", stats.guest_checked ?? "—"],
    ["现场真实人数", stats.onsite_total ?? stats.checked ?? "—"],
    ["本班签到率", typeof stats.rate === "number" ? stats.rate / 100 : "—"]
  ];
}

export function participationRateLabel(rate, digits = 0) {
  return typeof rate === "number" && Number.isFinite(rate)
    ? `${digits ? (rate * 100).toFixed(digits) : Math.round(rate * 100)}%`
    : "—";
}

export function participationTableRows(result = {}) {
  const rows = (result.group_statistics || []).map(group => ({
    ...group,
    isTotal: false
  }));
  const total = result.class_statistics;
  if (total?.staff_present_count)
    rows.push({
      group_name: "本班师资（额外去重到场）",
      roster_count: "—",
      present_count: total.staff_present_count,
      participation_rate: null,
      isStaff: true,
      isTotal: false
    });
  if (total)
    rows.push({
      ...total,
      group_name: `${total.class_name || "班级"}参会率`,
      isTotal: true
    });
  return rows;
}

export function participationScene(result = {}, sceneId = "overall") {
  if (sceneId === "overall") return result;
  const scene = (result.class_session_statistics || []).find(row => row.event_id === sceneId);
  return {
    ...result,
    class_statistics: scene ? { ...scene, class_name: result.class_statistics?.class_name } : null,
    group_statistics: scene?.group_statistics || [],
    group_totals: scene?.group_totals || null,
    group_statistics_basis: "仅统计当前选择的场次；班级精进组、观摩组免要求，本班正式师资沿用既有例外规则。",
    group_statistics_message: scene ? (scene.unresolved_count ? "本场存在待核对身份，参会率暂不展示。" : "") : "本场统计暂不可用，请刷新重试。"
  };
}

export function attendanceGroupSummaryRows(result = {}) {
  return [
    ["小组", "本组在册人数", "本次班会去重到场人数", "班会小组参会率"],
    ...participationTableRows(result).map(row => [
      row.group_name,
      row.roster_count,
      row.present_count,
      typeof row.participation_rate === "number" ? row.participation_rate : "—"
    ]),
    [],
    [
      "统计口径",
      result.group_statistics_basis || "本次班会日间去重到场人数 / 当前在册人数"
    ],
    ...(result.group_statistics_message
      ? [["待核对", result.group_statistics_message]]
      : [])
  ];
}
