<script setup lang="ts">
import { computed, onMounted, onUnmounted, reactive, ref, watch } from "vue";
import { ElMessage, ElMessageBox } from "element-plus";
import dayjs from "dayjs";
import { hasPerms } from "@/utils/auth";
import AttendanceImportSummary from "./components/attendance-import-summary.vue";
import AttendanceParticipationSummary from "./components/attendance-participation-summary.vue";
import {
  manageAttendance,
  downloadSigninWorkbook,
  generateAttendanceCode,
  generateCommonAttendanceCode,
  type ManagedEvent,
  type EngineResult,
  type AttendanceManagementOperation,
  type AttendanceCode
} from "@/api/attendance-management";
import {
  parseAttendanceRows,
  buildRosterQuality,
  attendanceGroupLabel,
  attendanceNameFromFile
} from "@/utils/attendanceImportParser.mjs";
import {
  activityTypes,
  activityTypeLabel,
  activitySessionLabel,
  activityDisplayTitle,
  lifecycleLabels,
  checkinLabels,
  rosterSelection,
  chinaLocalDateTime,
  canMaintainRegistration,
  scopedRosterOptions,
  manualCheckinReason,
  attendanceEventEnded,
  compareAttendanceGroups,
  filterAttendanceRows
} from "@/utils/attendanceManagement.mjs";

defineOptions({ name: "CheckinManagement" });
const permission = (action: string) => hasPerms(`attendance:${action}`);
const loading = ref(false);
const busy = ref(false);
const error = ref("");
const events = ref<ManagedEvent[]>([]);
const selected = ref<ManagedEvent | null>(null);
const workspaceVisible = ref(false);
const activeEventId = ref("");
const page = ref(1);
const hasMore = ref(false);
const filters = reactive({
  keyword: "",
  activity_type: "",
  lifecycle_status: "",
  date_from: dayjs().subtract(30, "day").format("YYYY-MM-DD"),
  date_to: dayjs().add(30, "day").format("YYYY-MM-DD")
});
const stats = ref<EngineResult | null>(null);
const people = ref<any[]>([]);
const hasDinnerTables = computed(() =>
  people.value.some(row => String(row.dinner_table_num ?? "").trim() !== "")
);
const detailLoading = ref(false);
const refreshedAt = ref("");
const personFilter = ref("all");
const personKeyword = ref("");
const autoRefresh = ref(true);
const konpaReviews = ref<Record<string, any>>({});
const konpaSummary = ref<EngineResult | null>(null);
const konpaLoadError = ref("");
const konpaChoiceFields = [
  { key: "morning_choice", label: "上午意向" },
  { key: "afternoon_choice", label: "下午意向" }
] as const;
const konpaIntentRows = computed(() => Object.values(konpaReviews.value));
const konpaIntentCounts = computed(() => konpaChoiceFields.map(({ key, label }) => ({
  label,
  attending: konpaIntentRows.value.filter(row => row[key] === true).length,
  absent: konpaIntentRows.value.filter(row => row[key] === false).length,
  unanswered: konpaIntentRows.value.filter(row => typeof row[key] !== "boolean").length
})));
function konpaChoiceLabel(choice: unknown) {
  return choice === true ? "参加" : choice === false ? "不参加" : "未选择";
}
const refreshClock = ref(Date.now());
const sessions = computed(() =>
  selected.value?.sessions?.length
    ? selected.value.sessions
    : selected.value
      ? [selected.value]
      : []
);
const currentEvent = computed(
  () =>
    sessions.value.find(item => item.event_id === activeEventId.value) || null
);
const konpaSession = computed(() => sessions.value.find(
  session => session.session_code === "KONPA" && session.lifecycle_status === "CONFIRMED"
));
const eventEnded = computed(() => attendanceEventEnded(sessions.value, refreshClock.value));
const isKonpa = computed(() => currentEvent.value?.session_code === "KONPA");
watch(eventEnded, ended => { if (ended) autoRefresh.value = false; });
function konpaPendingAttendance(registrationId: string) {
  const review = konpaReviews.value[registrationId];
  return review?.choice === true && (review.status === "PENDING" || review.status === "REVIEWED");
}

const visiblePeople = computed(() =>
  filterAttendanceRows(people.value, personFilter.value, personKeyword.value)
    .sort((left, right) => (
      isKonpa.value
        ? Number(konpaPendingAttendance(right.registration_id)) - Number(konpaPendingAttendance(left.registration_id))
        : 0
    ) || compareAttendanceGroups(
      attendanceGroupLabel(left, currentEvent.value?.activity_type),
      attendanceGroupLabel(right, currentEvent.value?.activity_type)
    ))
);
const showBatchCheckin = computed(
  () => permission("manage") && (isKonpa.value || personFilter.value === "pending")
);
const batchEligible = computed(() => new Set<string>(
  showBatchCheckin.value ? visiblePeople.value
    .filter(row => row.registration_id && (isKonpa.value
      ? konpaPendingAttendance(row.registration_id) && !!konpaReviews.value[row.registration_id]?.revision
      : !manualCheckinReason(currentEvent.value, row, false, refreshClock.value)))
    .map(row => String(row.registration_id)) : []
));
const selectedCheckins = ref(new Set<string>());
const batchConfirming = ref(false);
const batchProgress = ref<{ completed: number; total: number } | null>(null);
const batchDisabled = computed(() => busy.value || detailLoading.value || batchConfirming.value);
let selectionContext = 0;
watch([activeEventId, personFilter, personKeyword, workspaceVisible], () => {
  selectedCheckins.value = new Set();
  selectionContext++;
}, { flush: "sync" });
watch(batchEligible, eligible => {
  selectedCheckins.value = new Set([...selectedCheckins.value].filter(id => eligible.has(id)));
}, { flush: "sync" });

function selectAllCheckins(value: boolean | string | number) {
  if (!batchDisabled.value) selectedCheckins.value = new Set(value === true ? batchEligible.value : []);
}

function selectCheckin(id: string, value: boolean | string | number) {
  if (batchDisabled.value || !batchEligible.value.has(id)) return;
  const selected = new Set(selectedCheckins.value);
  if (value === true) selected.add(id);
  else selected.delete(id);
  selectedCheckins.value = selected;
}

const groupRows = computed(() =>
  Object.entries(stats.value?.groups || {}).map(
    ([name, counts]: [string, any]) => ({ name, ...counts })
  )
);
const allowRoster = computed(
  () => permission("import") && canMaintainRegistration(currentEvent.value)
);
const allowExcel = computed(
  () =>
    permission("import") &&
    currentEvent.value?.checkin_status === "upcoming" &&
    !["class_meeting", "group_meeting"].includes(
      currentEvent.value?.activity_type
    )
);
let timer: ReturnType<typeof setInterval> | undefined;
let detailSequence = 0;

const editorVisible = ref(false);
const editingId = ref("");
const meetingSessions = ref<ManagedEvent[]>([]);
const meetingTimeFields = [
  ["checkin_start_at", "签到开放"],
  ["scheduled_start_at", "正式开始"],
  ["checkin_end_at", "签到截止"],
  ["scheduled_end_at", "正式结束"]
] as const;
const meetingTimes = ref<Record<string, Record<string, string>>>({});
let meetingDate = "";
const editorActivityTypes = computed(() =>
  activityTypes.filter(
    ([value]) => value !== "group_meeting" || Boolean(editingId.value)
  )
);
const creationAttendees = ref<any[]>([]);
const creationFilename = ref("");
const creationDefaultName = ref("");
const creationGroupField = ref("");
const creationQuality = ref<any>(null);
const creationHeaderRow = ref(0);
const creationColumns = ref<Record<string, number> | null>(null);
const creationPreview = ref<EngineResult | null>(null);
const creationPreviewFingerprint = ref("");
const editor = reactive<Record<string, any>>({
  event_name: "",
  event_date: "",
  activity_type: "course",
  checkin_start_at: "",
  checkin_end_at: "",
  scheduled_start_at: "",
  scheduled_end_at: ""
});
const classOptions = ref<any[]>([]);
const groupOptions = ref<any[]>([]);
const orgOptions = ref<any[]>([]);
const organizations = ref<any[]>([]);
const rosterOptionId = ref("");
const regionId = ref("");
const allRosterOptions = computed(() =>
  editor.activity_type === "group_meeting"
    ? groupOptions.value
    : classOptions.value
);
const rosterOptions = computed(() =>
  scopedRosterOptions(
    allRosterOptions.value,
    [...organizations.value, ...classOptions.value],
    regionId.value
  )
);
const automaticClassName = computed(
  () => !editingId.value && editor.activity_type === "class_meeting"
);
const selectedRosterOption = computed(() =>
  rosterOptions.value.find(item => item.id === rosterOptionId.value)
);
const rosterMembers = ref<any[]>([]);
const rosterVersion = ref<any>(null);
const rosterSource = ref("");
const importTarget = ref("");
const importVisible = ref(false);
const importAttendees = ref<any[]>([]);
const importGroupField = ref("");
const importHeaderRow = ref(0);
const importFilename = ref("");
const importQuality = ref<any>(null);
const importColumns = ref<Record<string, number> | null>(null);
const preview = ref<EngineResult | null>(null);
const previewFingerprint = ref("");
const sessionTimes = reactive<Record<string, string>>({});
const sessionPrefixes = [
  { code: "MORNING", prefix: "morning", label: "上午" },
  { code: "AFTERNOON", prefix: "afternoon", label: "下午" },
  { code: "KONPA", prefix: "konpa", label: "空巴时段（出席与计分记录）" }
];
const manualVisible = ref(false);
const rosterReconciliation = ref<EngineResult | null>(null);
const rosterReconciliationVisible = ref(false);
const manual = reactive({
  name: "",
  phone: "",
  company: "",
  center: "",
  class_name: "",
  group_name: ""
});
const codeVisible = ref(false);
const code = ref<AttendanceCode | null>(null);
const codeVersion = ref<"develop" | "trial" | "release">("develop");
const codeEvent = ref<ManagedEvent | null>(null);
const codeKind = ref<"session" | "common">("session");
const codeError = ref("");
const codeImage = computed(() =>
  code.value?.image_base64
    ? `data:${code.value.mime_type || "image/png"};base64,${code.value.image_base64}`
    : ""
);

function messageOf(e: any) {
  return (
    e?.response?.data?.detail?.message ||
    e?.response?.data?.detail ||
    e?.message ||
    "操作失败，请稍后重试"
  );
}
function timeLabel(value: string) {
  return chinaLocalDateTime(value).replace("T", " ") || "未配置";
}
function eventName(event: any) {
  return activityDisplayTitle(event?.name, event?.activity_type);
}
function sessionName(event: any) {
  return activitySessionLabel(
    event?.activity_type || selected.value?.activity_type,
    event?.session_code
  );
}
function roleLabel(row: any) {
  return (
    row.attendance_role_label ||
    {
      HOME_CLASS_MEMBER: "本班",
      CROSS_CLASS_MEMBER: "外班学长",
      GUEST: "来宾",
      NON_MEMBER: "非塾生"
    }[row.attendance_role] ||
    "参加人"
  );
}
function checked(row: any) {
  return row.checked === true || Boolean(row.checked_at);
}
function rowStatus(row: any) {
  return checked(row)
    ? "已签到"
    : { late: "预计迟到", leave: "请假", pending: "未签到" }[
        row.attendance_status
      ] || "未签到";
}
async function perform(action: () => Promise<void>) {
  if (busy.value) return;
  busy.value = true;
  error.value = "";
  try {
    await action();
  } catch (e) {
    error.value = messageOf(e);
    ElMessage.error(error.value);
  } finally {
    busy.value = false;
  }
}

async function loadEvents(reset = false) {
  if (!permission("view")) return;
  if (reset) page.value = 1;
  loading.value = true;
  try {
    const result = await manageAttendance("admin_events", {
      ...filters,
      page: page.value,
      page_size: 20
    });
    events.value = result.items || result.events || [];
    hasMore.value = Boolean(result.has_more);
    if (selected.value) {
      const replacement = events.value.find(
        item =>
          item.event_id === selected.value.event_id ||
          item.sessions?.some(
            session => session.event_id === activeEventId.value
          )
      );
      if (replacement) selected.value = replacement;
    }
    error.value = "";
  } catch (e) {
    error.value = messageOf(e);
  } finally {
    loading.value = false;
  }
}
async function selectEvent(item: any) {
  selected.value = item;
  refreshClock.value = Date.now();
  autoRefresh.value = !eventEnded.value;
  workspaceVisible.value = true;
  personFilter.value = "all";
  personKeyword.value = "";
  await switchSession(
    (
      item.sessions?.find(session => session.checkin_status === "open") ||
      item.sessions?.[0] ||
      item
    ).event_id
  );
}
async function confirmEvent(item: any) {
  await selectEvent(item);
  await changeLifecycle("CONFIRMED");
}
async function refreshDetail(quiet = false) {
  if (!activeEventId.value || detailLoading.value) return;
  const eventId = activeEventId.value;
  const sequence = ++detailSequence;
  detailLoading.value = true;
  try {
    const konpaEventId = konpaSession.value?.event_id;
    const [summary, detail, review] = await Promise.all([
      manageAttendance("stats", { event_id: eventId }),
      manageAttendance("event_detail", { event_id: eventId }),
      konpaEventId
        ? manageAttendance("konpa_list", { event_id: konpaEventId })
            .then(data => ({ data, error: "" }))
            .catch(error => ({ data: null, error: messageOf(error) }))
        : null
    ]);
    if (eventId !== activeEventId.value || sequence !== detailSequence) return;
    stats.value = summary;
    people.value = detail.rows || [];
    konpaSummary.value = review?.data ?? null;
    konpaLoadError.value = review?.error ?? "";
    konpaReviews.value = Object.fromEntries(
      (review?.data?.rows || []).map(row => [row.registration_id, row])
    );
    if (detail.event && selected.value) {
      if (selected.value.sessions?.length) {
        selected.value = {
          ...selected.value,
          sessions: selected.value.sessions.map(item =>
            item.event_id === eventId ? { ...item, ...detail.event } : item
          )
        };
      } else selected.value = { ...selected.value, ...detail.event };
    }
    refreshedAt.value = dayjs().format("HH:mm:ss");
    error.value = "";
  } catch (e) {
    error.value = messageOf(e);
    if (!quiet) ElMessage.error(error.value);
  } finally {
    if (sequence === detailSequence) detailLoading.value = false;
  }
}
async function switchSession(eventId: string) {
  ++detailSequence;
  activeEventId.value = eventId;
  stats.value = null;
  people.value = [];
  konpaReviews.value = {};
  konpaSummary.value = null;
  konpaLoadError.value = "";
  // Finish the previous read before starting the next; stale results are discarded.
  detailLoading.value = false;
  await refreshDetail();
}

function saveKonpaAttendance(eventId: string, registrationId: string, revision: string, choice: boolean) {
  return manageAttendance("konpa_attendance", {
    event_id: eventId,
    registration_id: registrationId,
    expected_revision: revision,
    choice
  });
}

async function recordKonpaAttendance(row: any, choice: boolean) {
  const review = konpaReviews.value[row.registration_id];
  if (busy.value || !isKonpa.value || !review) return;
  busy.value = true;
  try {
    await saveKonpaAttendance(activeEventId.value, row.registration_id, review.revision, choice);
    ElMessage.success(choice ? "已确认参加" : "已确认未参加");
  } catch (e) {
    ElMessage.error(messageOf(e));
  } finally {
    await refreshDetail();
    busy.value = false;
  }
}
async function reloadAfterMutation() {
  await loadEvents();
  await refreshDetail();
}
async function loadRosterOptions() {
  const result = await manageAttendance("ops_roster_options");
  classOptions.value = result.classes || result.class_options || [];
  groupOptions.value = (result.groups || result.group_options || []).map(
    item => {
      const homeClass = classOptions.value.find(
        option => option.id === (item.class_org_unit_id || item.parent_id)
      );
      return {
        ...item,
        org_unit_id: item.org_unit_id || homeClass?.parent_id || "",
        class_name: item.class_name || homeClass?.name || ""
      };
    }
  );
  orgOptions.value = result.centers || result.org_units || [];
  organizations.value = result.org_units || orgOptions.value;
}
function changeEditorDate() {
  if (!meetingSessions.value.length) {
    if (!editingId.value) setDateDefaults();
    return;
  }
  if (!editor.event_date) return;
  const offset = dayjs(editor.event_date).diff(dayjs(meetingDate), "day");
  for (const times of Object.values(meetingTimes.value)) {
    for (const [key, value] of Object.entries(times)) {
      if (value) times[key] = dayjs(value).add(offset, "day").format("YYYY-MM-DDTHH:mm");
    }
  }
  meetingDate = editor.event_date;
}
function setDateDefaults() {
  if (!editor.event_date) return;
  editor.checkin_start_at = `${editor.event_date}T00:00`;
  editor.checkin_end_at = `${editor.event_date}T23:59`;
  sessionTimes.konpa_scheduled_start = `${editor.event_date}T18:00`;
  sessionTimes.konpa_scheduled_end = `${editor.event_date}T20:30`;
  const defaults = {
    morning: ["07:30", "09:00", "10:30", "12:00"],
    afternoon: ["12:10", "13:30", "15:00", "17:00"]
  };
  for (const [prefix, times] of Object.entries(defaults)) {
    [
      "checkin_start",
      "scheduled_start",
      "checkin_end",
      "scheduled_end"
    ].forEach(
      (key, index) =>
        (sessionTimes[`${prefix}_${key}`] =
          `${editor.event_date}T${times[index]}`)
    );
  }
}
async function openEditor(item?: ManagedEvent) {
  if (busy.value) return;
  editingId.value = item?.event_id || "";
  rosterOptionId.value = "";
  regionId.value = item?.org_unit_id || "";
  rosterMembers.value = [];
  rosterVersion.value = null;
  rosterSource.value = "";
  importAttendees.value = [];
  preview.value = null;
  resetCreationImport();
  creationDefaultName.value = "";
  Object.assign(editor, {
    event_name: item?.name || "",
    event_date: item?.event_date || dayjs().format("YYYY-MM-DD"),
    activity_type: item?.activity_type || "course",
    checkin_start_at: chinaLocalDateTime(item?.checkin_start_at),
    checkin_end_at: chinaLocalDateTime(item?.checkin_end_at),
    scheduled_start_at: chinaLocalDateTime(item?.scheduled_start_at),
    scheduled_end_at: chinaLocalDateTime(item?.scheduled_end_at)
  });
  meetingSessions.value = item?.activity_type === "class_meeting" && item.event_group_id
    ? selected.value?.sessions || []
    : [];
  if (item?.activity_type === "class_meeting" && item.event_group_id && !meetingSessions.value.length) {
    ElMessage.error("班会场次尚未加载，请刷新后再编辑");
    return;
  }
  meetingDate = editor.event_date;
  meetingTimes.value = Object.fromEntries(meetingSessions.value.map(session => [
    session.event_id,
    Object.fromEntries(meetingTimeFields.map(([field]) => [
      field, chinaLocalDateTime(session[field])
    ]))
  ]));
  if (!item) setDateDefaults();
  editorVisible.value = true;
  await perform(async () => {
    await loadRosterOptions();
    if (item) {
      // Existing class events store their trusted class ID as org_unit_id.
      // Restore the parent selector without changing that event identity.
      let id =
        item.group_org_unit_id || item.class_org_unit_id || item.org_unit_id;
      const parents = new Map(
        [
          ...organizations.value,
          ...classOptions.value,
          ...groupOptions.value
        ].map(option => [option.id, option.parent_id])
      );
      const seen = new Set();
      while (
        id &&
        !orgOptions.value.some(option => option.id === id) &&
        !seen.has(id)
      ) {
        seen.add(id);
        id = parents.get(id);
      }
      regionId.value = id || item.org_unit_id || "";
    }
    rosterOptionId.value =
      item?.group_org_unit_id || item?.class_org_unit_id || "";
  });
}
function organizationFields() {
  if (selectedRosterOption.value) {
    const identity = rosterSelection(
      selectedRosterOption.value,
      editor.activity_type === "group_meeting" ? "group" : "class"
    );
    const original = currentEvent.value;
    if (
      editingId.value &&
      original &&
      identity.class_org_unit_id === (original.class_org_unit_id || "") &&
      identity.group_org_unit_id === (original.group_org_unit_id || "")
    ) {
      identity.org_unit_id = original.org_unit_id || identity.org_unit_id;
      identity.center_name ||= original.center_name || "";
    }
    return identity;
  }
  if (["class_meeting", "group_meeting"].includes(editor.activity_type))
    throw new Error("请选择已确认组织 ID 的班级或小组");
  if (!regionId.value) throw new Error("请选择活动所属组织 / 分中心");
  return {
    org_unit_id: regionId.value || "",
    class_org_unit_id: "",
    group_org_unit_id: "",
    center_name:
      orgOptions.value.find(item => item.id === regionId.value)?.name || "",
    class_name: "",
    group_name: ""
  };
}
function editorMetadata() {
  if (!editor.event_name.trim()) throw new Error("请填写活动名称");
  if (editingId.value && currentEvent.value?.session_code === "KONPA") {
    const { checkin_start_at, checkin_end_at, ...fields } = editor;
    if (!fields.scheduled_start_at || fields.scheduled_start_at >= fields.scheduled_end_at)
      throw new Error("空巴正式结束必须晚于正式开始");
    return { ...fields, ...organizationFields() };
  }
  if (!editor.event_date || !editor.checkin_start_at || !editor.checkin_end_at)
    throw new Error("请填写活动日期和签到时间");
  if (editor.checkin_start_at >= editor.checkin_end_at)
    throw new Error("签到截止时间必须晚于开放时间");
  return { ...editor, ...organizationFields() };
}
async function readRoster() {
  await perform(async () => {
    const identity = rosterSelection(
      selectedRosterOption.value,
      editor.activity_type === "group_meeting" ? "group" : "class"
    );
    const result = await manageAttendance("ops_roster_members", identity);
    rosterMembers.value = result.attendees || [];
    rosterVersion.value = result.version || null;
    rosterSource.value = "ops_roster";
    if (!rosterMembers.value.length)
      throw new Error("当前可信组织名单为空，请核对组织关系");
    ElMessage.success(`已读取 ${rosterMembers.value.length} 名学员`);
  });
}
async function saveEditor() {
  await perform(async () => {
    if (!editor.event_name.trim()) throw new Error("请填写活动名称");
    if (!editor.event_date) throw new Error("请填写活动日期");
    if (!editingId.value && editor.activity_type === "group_meeting")
      throw new Error("小组学习会请由辅导员在学习会入口安排");
    let operation: AttendanceManagementOperation;
    let payload: Record<string, any>;
    if (meetingSessions.value.length) {
      operation = "event_update";
      payload = {
        event_id: editingId.value,
        event_date: editor.event_date,
        meeting_times: meetingTimes.value
      };
    } else if (!editingId.value && editor.activity_type === "class_meeting") {
      if (rosterSource.value !== "ops_roster" || !rosterMembers.value.length)
        throw new Error("请先读取当前班级的可信组织名单");
      if (!buildRosterQuality(rosterMembers.value).passed)
        throw new Error("组织名单资料异常，请修正后重新读取");
      operation = "create_class_meeting_sessions";
      payload = {
        event_name: editor.event_name,
        event_date: editor.event_date,
        ...organizationFields(),
        ...sessionTimes,
        group_field: "class_name",
        roster_source: "ops_roster",
        roster_members: rosterMembers.value,
        roster_version:
          rosterVersion.value?.file_name ||
          rosterVersion.value?.source_version ||
          ""
      };
    } else {
      payload = editorMetadata();
      if (editingId.value) {
        operation = "event_update";
        payload = {
          ...payload,
          event_id: editingId.value,
          name: editor.event_name
        };
        // Send only changed protected fields: a name-only edit stays possible after check-in begins.
        const original = currentEvent.value;
        for (const key of [
          "checkin_start_at",
          "checkin_end_at",
          "scheduled_start_at",
          "scheduled_end_at"
        ]) {
          if (payload[key] === chinaLocalDateTime(original?.[key]))
            delete payload[key];
        }
        for (const key of [
          "org_unit_id",
          "class_org_unit_id",
          "group_org_unit_id"
        ]) {
          if (String(payload[key] || "") === String(original?.[key] || ""))
            delete payload[key];
        }
      } else {
        if (!permission("import"))
          throw new Error("当前账号没有导入报名名单的权限");
        if (!creationAttendees.value.length)
          throw new Error("请上传报名表格并核对导入预览");
        if (
          !creationPreview.value ||
          creationPreviewFingerprint.value !== JSON.stringify(creationPayload())
        )
          throw new Error("活动信息或报名表已变化，请重新核对导入预览");
        operation = "upload";
        payload = {
          ...creationPayload(),
          preview_token: creationPreview.value.preview_token,
          preview_issued_at: creationPreview.value.preview_issued_at
        };
      }
    }
    let result;
    try {
      result = await manageAttendance(operation, payload);
    } catch (error: any) {
      const creating = !editingId.value;
      if (creating && (["ECONNABORTED", "ETIMEDOUT", "ERR_NETWORK"].includes(error?.code)
        || [502, 503, 504].includes(error?.response?.status))) {
        creationPreview.value = null;
        creationPreviewFingerprint.value = "";
        await loadEvents(true);
        throw new Error("保存结果待核对。请先在活动列表按名称和日期查找，确认未创建后再重新预览保存。");
      }
      throw error;
    }
    ElMessage.success(result.msg || "活动已保存");
    editorVisible.value = false;
    await loadEvents(true);
    if (editingId.value) await refreshDetail();
  });
}
function resetCreationImport() {
  creationAttendees.value = [];
  creationFilename.value = "";
  creationGroupField.value = "";
  creationQuality.value = null;
  creationHeaderRow.value = 0;
  creationColumns.value = null;
  creationPreview.value = null;
  creationPreviewFingerprint.value = "";
}
async function parseExcelFile(file: File) {
  const XLSX = await import("xlsx");
  const workbook = XLSX.read(await file.arrayBuffer(), { type: "array" });
  const cells = XLSX.utils.sheet_to_json(
    workbook.Sheets[workbook.SheetNames[0]],
    { header: 1, defval: "" }
  );
  const parsed = parseAttendanceRows(cells);
  if (!parsed.attendees.length) throw new Error("表格未包含可导入的报名记录");
  return parsed;
}
async function readCreationFile(e: Event) {
  const input = e.target as HTMLInputElement;
  const file = input.files?.[0];
  if (!file) return;
  resetCreationImport();
  await perform(async () => {
    const parsed = await parseExcelFile(file);
    creationAttendees.value = parsed.attendees;
    creationFilename.value = file.name;
    creationGroupField.value = parsed.groupField;
    creationQuality.value = parsed.quality;
    creationHeaderRow.value = parsed.headerRow;
    creationColumns.value = parsed.columns;
    editor.event_name = attendanceNameFromFile(
      file.name,
      editor.event_name,
      creationDefaultName.value
    );
    creationDefaultName.value = attendanceNameFromFile(file.name);
  });
  input.value = "";
}
function creationPayload() {
  return {
    ...editorMetadata(),
    attendees: creationAttendees.value,
    group_field: creationGroupField.value
  };
}
async function previewCreation() {
  creationPreview.value = null;
  await perform(async () => {
    if (!permission("import"))
      throw new Error("当前账号没有导入报名名单的权限");
    if (!creationAttendees.value.length) throw new Error("请先上传报名表格");
    const payload = creationPayload();
    const fingerprint = JSON.stringify(payload);
    creationPreview.value = await manageAttendance("upload_preview", payload);
    creationPreviewFingerprint.value = fingerprint;
  });
}
async function changeLifecycle(next: "DRAFT" | "CONFIRMED" | "CANCELLED") {
  if (!currentEvent.value) return;
  const targetNames = sessions.value.map(item => sessionName(item)).join("、");
  try {
    await ElMessageBox.confirm(
      `确定将“${selected.value.name}”${lifecycleLabels[next]}？本活动包含 ${targetNames}；操作将作用于全部场次。`,
      "活动状态",
      { type: next === "CANCELLED" ? "warning" : "info" }
    );
  } catch {
    return;
  }
  await perform(async () => {
    const result = await manageAttendance("event_lifecycle_update", {
      event_id: activeEventId.value,
      lifecycle_status: next,
      reason: "运营平台活动管理"
    });
    ElMessage.success(result.msg || "活动状态已更新");
    await reloadAfterMutation();
  });
}
async function toggleCheckin() {
  if (!currentEvent.value) return;
  const next =
    currentEvent.value.manual_status === "closed" ? "active" : "closed";
  try {
    await ElMessageBox.confirm(
      `${next === "closed" ? "关闭" : "开放"}当前“${sessionName(currentEvent.value)}”签到？开放仍受活动确认状态和签到时间限制。`,
      "场次签到状态"
    );
  } catch {
    return;
  }
  await perform(async () => {
    await manageAttendance("event_update", {
      event_id: activeEventId.value,
      status: next
    });
    ElMessage.success("场次签到状态已更新");
    await reloadAfterMutation();
  });
}
async function openImport() {
  importTarget.value = activeEventId.value;
  importAttendees.value = [];
  importFilename.value = "";
  importQuality.value = null;
  importColumns.value = null;
  importHeaderRow.value = 0;
  preview.value = null;
  importVisible.value = true;
}
async function readFile(e: Event) {
  const file = (e.target as HTMLInputElement).files?.[0];
  if (!file) return;
  preview.value = null;
  importAttendees.value = [];
  importColumns.value = null;
  importQuality.value = null;
  importFilename.value = "";
  importHeaderRow.value = 0;
  await perform(async () => {
    const parsed = await parseExcelFile(file);
    importAttendees.value = parsed.attendees;
    importGroupField.value = parsed.groupField;
    importHeaderRow.value = parsed.headerRow;
    importFilename.value = file.name;
    importQuality.value = parsed.quality;
    importColumns.value = parsed.columns;
    if (!parsed.attendees.length) throw new Error("表格未包含可导入的报名记录");
  });
  (e.target as HTMLInputElement).value = "";
}
function importPayload() {
  return {
    event_id: importTarget.value,
    attendees: importAttendees.value,
    group_field: importGroupField.value
  };
}
function importFingerprint() {
  return JSON.stringify(importPayload());
}
async function previewImport() {
  await perform(async () => {
    if (!importAttendees.value.length) throw new Error("请先选择报名表");
    const fingerprint = importFingerprint();
    preview.value = await manageAttendance("import_preview", importPayload());
    previewFingerprint.value = fingerprint;
  });
}
async function applyImport() {
  await perform(async () => {
    if (!preview.value || previewFingerprint.value !== importFingerprint())
      throw new Error("名单已变化，请重新预览");
    const result = await manageAttendance("import_apply", {
      ...importPayload(),
      preview_token: preview.value.preview_token,
      preview_issued_at: preview.value.preview_issued_at
    });
    ElMessage.success(result.msg || "报名名单已导入");
    importVisible.value = false;
    await reloadAfterMutation();
  });
}
async function syncRoster() {
  try {
    await ElMessageBox.confirm(
      "按当前可信组织关系，仅增补本场及后续未开始场次的名单？已有报名和签到事实保留。",
      "同步组织名单"
    );
  } catch {
    return;
  }
  await perform(async () => {
    const result = await manageAttendance("sync_class_roster", {
      event_id: activeEventId.value
    });
    ElMessage.success(result.msg || "组织名单已同步");
    await reloadAfterMutation();
  });
}
async function showRosterReconciliation() {
  await perform(async () => {
    rosterReconciliation.value = await manageAttendance(
      "class_roster_reconciliation",
      { event_id: activeEventId.value }
    );
    rosterReconciliationVisible.value = true;
  });
}
function openManual() {
  Object.assign(manual, {
    name: "",
    phone: "",
    company: "",
    center: "",
    class_name: "",
    group_name: ""
  });
  manualVisible.value = true;
}
async function saveManual() {
  await perform(async () => {
    if (!manual.name.trim()) throw new Error("请填写来宾姓名");
    await manageAttendance("registration", {
      event_id: activeEventId.value,
      ...manual
    });
    manualVisible.value = false;
    manual.phone = "";
    ElMessage.success("临时报名已新增");
    await reloadAfterMutation();
  });
}
async function updatePerson(row: any, status: string) {
  await perform(async () => {
    await manageAttendance("attendance_status", {
      event_id: activeEventId.value,
      registration_id: row.registration_id,
      status,
      note: ""
    });
    await refreshDetail();
  });
}
async function removePerson(row: any) {
  try {
    await ElMessageBox.confirm(
      `删除“${row.registered_display_name || row.registered_name || row.name}”这一个报名名额？已签到记录不可删除。`,
      "删除报名",
      { type: "warning" }
    );
  } catch {
    return;
  }
  await perform(async () => {
    await manageAttendance("registration_delete", {
      event_id: activeEventId.value,
      registration_id: row.registration_id
    });
    await reloadAfterMutation();
  });
}
async function confirmPerson(row: any) {
  const reason = manualCheckinReason(currentEvent.value, row, busy.value);
  if (reason) {
    ElMessage.warning(reason);
    return;
  }
  try {
    await ElMessageBox.confirm(
      `确认“${row.registered_display_name || row.registered_name || row.name}”本人现场到场？团队实际参加人请由小程序团队确认入口填写，不能覆盖报名联系人。`,
      "人工确认签到"
    );
  } catch {
    return;
  }
  await perform(async () => {
    const result = await manageAttendance("manual_checkin", {
      event_id: activeEventId.value,
      registration_id: row.registration_id
    });
    ElMessage.success(result.msg || "签到已确认");
    await reloadAfterMutation();
  });
}
async function confirmSelectedCheckins() {
  const event = currentEvent.value;
  if (!event || batchDisabled.value || !selectedCheckins.value.size) return;
  const eventId = event.event_id;
  const context = selectionContext;
  const sameView = () => context === selectionContext && workspaceVisible.value && activeEventId.value === eventId;
  const rows = visiblePeople.value.filter(row => selectedCheckins.value.has(String(row.registration_id)));
  if (!rows.length) return;
  const konpa = isKonpa.value;
  const revisions = Object.fromEntries(rows.map(row => [row.registration_id, konpaReviews.value[row.registration_id]?.revision]));
  batchConfirming.value = true;
  try {
    await ElMessageBox.confirm(
      `确认「${eventName(selected.value)} · ${sessionName(event)}」所选 ${rows.length} 人均已现场到场？`,
      konpa ? "批量确认参加空巴" : "批量人工签到",
      { type: "warning", confirmButtonText: konpa ? "确认参加" : "确认签到" }
    );
  } catch {
    return;
  } finally {
    batchConfirming.value = false;
  }
  if (!sameView() || busy.value || detailLoading.value) return;
  refreshClock.value = Date.now();
  if (rows.some(row => !batchEligible.value.has(String(row.registration_id)) ||
    (konpa && revisions[row.registration_id] !== konpaReviews.value[row.registration_id]?.revision))) {
    ElMessage.warning("名单已变化，请核对后重新确认");
    return;
  }
  await perform(async () => {
    let saved = 0, already = 0, completed = 0;
    const failed: string[] = [];
    batchProgress.value = { completed, total: rows.length };
    try {
      for (let index = 0; index < rows.length && sameView(); index += 3) {
        await Promise.all(rows.slice(index, index + 3).map(async row => {
          try {
            const result = konpa
              ? await saveKonpaAttendance(eventId, row.registration_id, revisions[row.registration_id], true)
              : await manageAttendance("manual_checkin", {
                  event_id: eventId,
                  registration_id: row.registration_id
                });
            if (result.already) already++;
            else saved++;
          } catch {
            failed.push(row.registered_display_name || row.registered_name || row.name || "未命名报名");
          } finally {
            batchProgress.value = { completed: ++completed, total: rows.length };
          }
        }));
      }
      if (sameView()) {
        selectedCheckins.value = new Set();
        if (konpa) await refreshDetail();
        else await reloadAfterMutation();
      }
      const remaining = rows.length - completed;
      const outcome = konpa ? `确认参加空巴成功 ${saved} 人` : `人工签到成功 ${saved} 人，提交前已签到 ${already} 人`;
      const summary = `${outcome}，结果待核对 ${failed.length} 人${remaining ? `，未提交 ${remaining} 人` : ""}。`;
      if (failed.length || remaining) {
        const preview = failed.slice(0, 8).join("、");
        await ElMessageBox.alert(
          summary + (preview ? `待核对：${preview}${failed.length > 8 ? "等" : ""}。请刷新名单后核对实际结果。` : ""),
          "批量签到结果"
        );
      } else {
        ElMessage.success(summary);
      }
    } finally {
      batchProgress.value = null;
    }
  });
}
async function exportExcel() {
  await perform(async () => {
    const target = currentEvent.value;
    const response = await downloadSigninWorkbook(activeEventId.value);
    const blob = response instanceof Blob ? response : new Blob([response], { type: "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet" });
    const url = URL.createObjectURL(blob);
    const anchor = document.createElement("a");
    anchor.href = url;
    anchor.download = `${eventName(target)}-${sessionName(target)}.xlsx`;
    document.body.appendChild(anchor);anchor.click();anchor.remove();URL.revokeObjectURL(url);
    ElMessage.success("签到明细与参会汇总已导出");
  });
}
async function openCode() {
  codeKind.value = "session";
  codeEvent.value = currentEvent.value;
  code.value = null;
  codeVisible.value = true;
  await createCode();
}
async function openCommonCode() {
  codeKind.value = "common";
  codeEvent.value = null;
  code.value = null;
  codeVisible.value = true;
  await createCode();
}
async function createCode() {
  codeError.value = "";
  await perform(async () => {
    if (codeKind.value === "session" && !codeEvent.value?.event_id)
      throw new Error("请先选择场次");
    code.value = null;
    try {
      code.value =
        codeKind.value === "common"
          ? await generateCommonAttendanceCode(codeVersion.value)
          : await generateAttendanceCode(
              codeEvent.value.event_id,
              codeVersion.value
            );
    } catch (e) {
      codeError.value = messageOf(e);
      throw e;
    }
  });
}
function downloadCode() {
  if (!codeImage.value) return;
  const anchor = document.createElement("a");
  anchor.href = codeImage.value;
  anchor.download =
    codeKind.value === "common"
      ? `通用签到码-${code.value.env_version}.png`
      : `${eventName(codeEvent.value)}-${sessionName(codeEvent.value)}-签到码.png`;
  anchor.click();
}
watch(
  () => editor.activity_type,
  () => {
    resetCreationImport();
    rosterOptionId.value = "";
    rosterMembers.value = [];
    rosterSource.value = "";
  }
);
watch(rosterOptionId, () => {
  rosterMembers.value = [];
  rosterVersion.value = null;
  rosterSource.value = "";
});
watch(regionId, () => {
  if (!rosterOptions.value.some(item => item.id === rosterOptionId.value))
    rosterOptionId.value = "";
  rosterMembers.value = [];
  rosterVersion.value = null;
  rosterSource.value = "";
});
watch([automaticClassName, selectedRosterOption], () => {
  if (automaticClassName.value)
    editor.event_name = selectedRosterOption.value
      ? `${selectedRosterOption.value.name}班级学习会`
      : "";
});
watch(codeVersion, () => {
  code.value = null;
});
onMounted(async () => {
  await loadEvents();
  timer = setInterval(() => {
    refreshClock.value = Date.now();
    if (
      autoRefresh.value &&
      !eventEnded.value &&
      workspaceVisible.value &&
      activeEventId.value &&
      !busy.value &&
      !document.hidden
    )
      void refreshDetail(true);
  }, 15000);
});
onUnmounted(() => {
  if (timer) clearInterval(timer);
  ++detailSequence;
});
</script>

<template>
  <div class="checkin-management">
    <section class="heading">
      <div>
        <h1>签到现场管理</h1>
        <p>创建活动、读取名单并管理每个场次的真实到场。</p>
      </div>
      <div class="actions">
        <el-button
          v-if="permission('code')"
          :disabled="busy"
          @click="openCommonCode"
          >通用签到码</el-button
        >
        <router-link to="/operations/activities"
          ><el-button>活动统计与学分记录</el-button></router-link
        ><el-button
          v-if="permission('create')"
          type="primary"
          :disabled="busy"
          @click="openEditor()"
          >创建活动</el-button
        >
      </div>
    </section>
    <el-alert
      v-if="error"
      :title="error"
      type="error"
      show-icon
      :closable="false"
      class="notice"
    />
    <el-alert
      v-if="!permission('view')"
      title="当前账号没有查看签到管理的权限"
      type="warning"
      :closable="false"
    />
    <template v-else>
      <el-card shadow="never" class="notice">
        <el-form inline @submit.prevent="loadEvents(true)">
          <el-form-item label="活动"
            ><el-input
              v-model="filters.keyword"
              placeholder="活动名称"
              clearable
          /></el-form-item>
          <el-form-item label="类型"
            ><el-select
              v-model="filters.activity_type"
              clearable
              style="width: 180px"
              ><el-option
                v-for="[value, label] in activityTypes"
                :key="value"
                :label="label"
                :value="value" /></el-select
          ></el-form-item>
          <el-form-item label="状态"
            ><el-select
              v-model="filters.lifecycle_status"
              clearable
              style="width: 130px"
              ><el-option
                v-for="(label, value) in lifecycleLabels"
                :key="value"
                :label="label"
                :value="value" /></el-select
          ></el-form-item>
          <el-form-item label="从"
            ><el-date-picker
              v-model="filters.date_from"
              value-format="YYYY-MM-DD"
              style="width: 150px"
          /></el-form-item>
          <el-form-item label="至"
            ><el-date-picker
              v-model="filters.date_to"
              value-format="YYYY-MM-DD"
              style="width: 150px"
          /></el-form-item>
          <el-form-item
            ><el-button native-type="submit" :loading="loading"
              >查询</el-button
            ></el-form-item
          >
        </el-form>
        <el-table
          :data="events"
          v-loading="loading"
          highlight-current-row
          @row-click="selectEvent"
        >
          <el-table-column prop="event_date" label="日期" width="115" />
          <el-table-column prop="name" label="活动" min-width="200"
            ><template #default="{ row }"
              ><strong>{{ eventName(row) }}</strong>
              <div class="muted">
                {{ row.class_name || row.center_name || "" }}
              </div></template
            ></el-table-column
          >
          <el-table-column label="类型" min-width="140"
            ><template #default="{ row }">{{
              activityTypeLabel(row.activity_type)
            }}</template></el-table-column
          >
          <el-table-column label="状态" width="100"
            ><template #default="{ row }"
              ><el-tag
                :type="
                  row.lifecycle_status === 'CONFIRMED' ? 'success' : 'info'
                "
                >{{ lifecycleLabels[row.lifecycle_status] || "待核对" }}</el-tag
              ></template
            ></el-table-column
          >
          <el-table-column label="场次" min-width="150"
            ><template #default="{ row }">{{
              (row.sessions || [row])
                .map(item =>
                  sessionName({
                    ...item,
                    activity_type: item.activity_type || row.activity_type
                  })
                )
                .join(" / ")
            }}</template></el-table-column
          >
          <el-table-column label="管理" width="200" fixed="right"
            ><template #default="{ row }"
              ><el-button
                v-if="permission('update') && row.lifecycle_status === 'DRAFT'"
                type="primary"
                :disabled="busy"
                @click.stop="confirmEvent(row)"
                >确认活动</el-button
              ><el-button type="primary" link @click.stop="selectEvent(row)"
                >管理活动</el-button
              ></template
            ></el-table-column
          >
        </el-table>
        <div class="pagination">
          <el-button
            :disabled="page <= 1 || loading"
            @click="
              page--;
              loadEvents();
            "
            >上一页</el-button
          ><span>第 {{ page }} 页</span
          ><el-button
            :disabled="!hasMore || loading"
            @click="
              page++;
              loadEvents();
            "
            >下一页</el-button
          >
        </div>
      </el-card>

      <el-drawer
        v-model="workspaceVisible"
        title="活动签到管理"
        size="min(1560px, 98vw)"
        class="attendance-workspace"
        :close-on-click-modal="false"
      >
        <el-card v-if="selected" shadow="never" v-loading="detailLoading">
          <template #header
            ><div class="heading">
              <div>
                <h2>{{ eventName(selected) }}</h2>
                <p>
                  {{ selected.event_date }} ·
                  {{
                    selected.class_name || selected.center_name || "未配置组织"
                  }}
                </p>
              </div>
              <div class="actions">
                <el-switch v-model="autoRefresh" :disabled="eventEnded" active-text="自动刷新" /><span
                  class="muted"
                  >{{ refreshedAt ? `更新于 ${refreshedAt}` : "" }}</span
                ><el-button :disabled="!!batchProgress" @click="refreshDetail()">刷新</el-button>
              </div>
            </div></template
          >
          <el-alert
            v-if="currentEvent?.lifecycle_status === 'DRAFT'"
            title="活动当前为草稿。核对活动与场次信息后，点击“确认活动”，再生成签到码。"
            type="warning"
            :closable="false"
            show-icon
            class="notice"
          />
          <el-alert
            v-if="error"
            :title="error"
            type="error"
            show-icon
            :closable="false"
            class="notice"
          />
          <div class="session-picker">
            <el-button
              v-for="session in sessions"
              :key="session.event_id"
              :type="activeEventId === session.event_id ? 'primary' : 'default'"
              @click="switchSession(session.event_id)"
              >{{ sessionName(session) }}
              ·
              {{ session.session_code === "KONPA" ? "出席确认" : checkinLabels[session.checkin_status] || "待核对" }}</el-button
            >
          </div>
          <p v-if="currentEvent?.session_code === 'KONPA'" class="muted">
            空巴出席由下午意向和后续核实确认。
          </p>
          <p v-else class="muted">
            签到时间：{{
              timeLabel(currentEvent?.checkin_start_at)
            }}
            至 {{ timeLabel(currentEvent?.checkin_end_at) }}
          </p>
          <div class="actions notice">
            <el-button
              v-if="permission('update')"
              :disabled="busy"
              @click="openEditor(currentEvent)"
              >{{ currentEvent?.activity_type === 'class_meeting' && currentEvent?.event_group_id
                ? '编辑整场班会时间' : '编辑当前场次' }}</el-button
            >
            <el-button
              v-if="
                permission('update') &&
                currentEvent?.lifecycle_status === 'DRAFT'
              "
              type="primary"
              :disabled="busy"
              @click="changeLifecycle('CONFIRMED')"
              >确认活动</el-button
            >
            <el-button
              v-if="
                permission('update') &&
                currentEvent?.lifecycle_status === 'CONFIRMED'
              "
              :disabled="busy"
              @click="changeLifecycle('DRAFT')"
              >退回草稿</el-button
            >
            <el-button
              v-if="
                permission('manage') &&
                currentEvent?.session_code !== 'KONPA' &&
                currentEvent?.lifecycle_status !== 'CANCELLED'
              "
              :disabled="busy"
              @click="toggleCheckin()"
              >{{
                currentEvent?.manual_status === "closed"
                  ? "开放签到"
                  : "关闭签到"
              }}</el-button
            >
            <el-button
              v-if="permission('code') && currentEvent?.session_code !== 'KONPA'"
              :disabled="busy || currentEvent?.lifecycle_status === 'CANCELLED'"
              @click="openCode()"
              >场次专用码</el-button
            >
            <el-button
              v-if="permission('export')"
              :disabled="busy"
              @click="exportExcel()"
              >导出 Excel</el-button
            >
            <el-button v-if="permission('code')" :disabled="busy" @click="openCommonCode">
              通用签到码
            </el-button>
            <details v-if="permission('manage') && currentEvent?.lifecycle_status !== 'CANCELLED'" class="more-actions">
              <summary>更多操作</summary>
              <el-button
                type="danger"
                plain
                :disabled="busy"
                @click="changeLifecycle('CANCELLED')"
              >取消活动</el-button>
            </details>
          </div>
          <div v-if="stats" class="summary">
            <el-statistic
              title="本班报名（含自愿参加）"
              :value="stats.home_class_total ?? stats.total ?? 0"
            />
            <el-statistic
              title="本班已签到（报名口径）"
              :value="stats.home_class_checked ?? stats.checked ?? 0"
            />
            <el-statistic
              title="外班实际到场"
              :value="stats.cross_class_checked || 0"
            />
            <el-statistic
              title="来宾实际到场"
              :value="stats.guest_checked || 0"
            />
            <el-statistic
              class="summary-focus"
              title="现场真实人数"
              :value="stats.onsite_total ?? stats.checked ?? 0"
            />
            <el-statistic
              class="summary-focus"
              title="报名签到率"
              :value="stats.rate || 0"
              suffix="%"
            />
          </div>
          <el-card v-if="konpaSession && (konpaSummary || konpaLoadError)" shadow="never" class="notice">
            <template #header><strong>空巴参加意向</strong></template>
            <el-alert
              v-if="konpaLoadError"
              title="暂时无法读取空巴意向，请刷新重试"
              type="warning"
              :closable="false"
            />
            <template v-else-if="konpaSummary">
              <div class="summary">
                <el-statistic title="最新预计参加" :value="konpaSummary.estimated_count" suffix="人" />
                <el-statistic title="已确认参加" :value="konpaSummary.confirmed_count" suffix="人" />
                <div v-for="counts in konpaIntentCounts" :key="counts.label">
                  <el-statistic :title="counts.label + ' · 选择参加'" :value="counts.attending" suffix="人" />
                  <div class="muted">不参加 {{ counts.absent }} 人 · 未选择 {{ counts.unanswered }} 人</div>
                </div>
              </div>
              <el-collapse class="notice">
                <el-collapse-item title="查看逐人上午、下午选择" name="konpa-intent">
                  <el-table :data="konpaIntentRows" row-key="registration_id" max-height="420" empty-text="暂无空巴名单">
                    <el-table-column prop="name" label="学长" min-width="110" />
                    <el-table-column prop="group_name" label="小组" min-width="110" />
                    <el-table-column v-for="field in konpaChoiceFields" :key="field.key" :label="field.label" min-width="110">
                      <template #default="{ row }">{{ konpaChoiceLabel(row[field.key]) }}</template>
                    </el-table-column>
                  </el-table>
                </el-collapse-item>
              </el-collapse>
            </template>
          </el-card>
          <AttendanceParticipationSummary
            v-if="
              String(currentEvent?.activity_type || '').toLowerCase() ===
              'class_meeting'
            "
            :result="stats"
            @select-scene="switchSession"
          />
          <el-alert
            title="报名联系人与实际参加人分别保留。外班参加保留原班级；预计迟到、请假属于跟进状态，最终到场以签到事实为准。"
            type="info"
            :closable="false"
            class="notice"
          />
          <div class="actions notice">
            <el-button
              v-if="permission('manage')"
              :disabled="busy || !canMaintainRegistration(currentEvent)"
              @click="openManual()"
              >新增临时报名</el-button
            >
            <el-button
              v-if="
                permission('import') &&
                !['class_meeting', 'group_meeting'].includes(
                  currentEvent?.activity_type
                )
              "
              :disabled="busy || !allowExcel"
              @click="openImport()"
              >Excel 追加报名名单</el-button
            >
            <el-button
              v-if="
                permission('import') &&
                currentEvent?.activity_type === 'class_meeting'
              "
              :disabled="busy || !allowRoster"
              @click="syncRoster()"
              >同步可信班级名单</el-button
            >
            <el-button
              v-if="currentEvent?.activity_type === 'class_meeting'"
              :disabled="busy"
              @click="showRosterReconciliation()"
              >班级名单对账</el-button
            >
          </div>
          <el-tabs v-model="personFilter">
            <el-tab-pane label="全部报名与实际到场" name="all" /><el-tab-pane
              label="已签到"
              name="checked"
            /><el-tab-pane
              :label="`未签到 (${stats?.pending || 0})`"
              name="pending"
            /><el-tab-pane
              :label="`预计迟到 (${stats?.late || 0})`"
              name="late"
            /><el-tab-pane
              :label="`请假 (${stats?.leave || 0})`"
              name="leave"
            /><el-tab-pane label="外班学长" name="cross" /><el-tab-pane
              label="团队实际到场"
              name="team"
            />
          </el-tabs>
          <el-input
            v-model="personKeyword"
            placeholder="搜索报名人、实际参加人、班级、公司"
            clearable
            class="people-search"
          />
          <div v-if="showBatchCheckin" class="actions notice">
            <el-button
              type="primary"
              :loading="!!batchProgress"
              :disabled="batchDisabled || !selectedCheckins.size"
              @click="confirmSelectedCheckins"
            >{{ batchProgress ? `已处理 ${batchProgress.completed}/${batchProgress.total}` : `${isKonpa ? "批量确认参加" : "批量人工签到"}（${selectedCheckins.size}）` }}</el-button>
            <span class="muted">{{ isKonpa ? "全选当前筛选下参加待确认的人员" : "全选仅包含当前筛选下可人工签到的人员" }}</span>
          </div>
          <el-table
            :data="visiblePeople"
            row-key="registration_id"
            max-height="620"
          >
            <el-table-column type="expand" width="48">
              <template #default="{ row }">
                <div class="person-details">
                  <dl>
                    <div><dt>原报名人</dt><dd>{{ row.registered_display_name || row.registered_name || row.name || "—" }}</dd></div>
                    <div><dt>身份</dt><dd>{{ roleLabel(row) }}{{ row.is_team ? " · 团队名额" : "" }}</dd></div>
                    <div><dt>分中心</dt><dd>{{ row.center || "—" }}</dd></div>
                    <div><dt>参加班级</dt><dd>{{ row.class_name || "—" }}</dd></div>
                    <div><dt>原班级</dt><dd>{{ row.home_class_name || "—" }}</dd></div>
                    <div><dt>公司</dt><dd>{{ row.company || "—" }}</dd></div>
                    <div v-if="checked(row)"><dt>签到时间</dt><dd>{{ timeLabel(row.checked_at) }}</dd></div>
                  </dl>
                  <div v-if="!isKonpa && !checked(row) && (permission('status') || permission('manage'))" class="actions">

                    <el-button
                      v-if="permission('status')"
                      size="small"
                      :disabled="
                        busy ||
                        !canMaintainRegistration(currentEvent) ||
                        currentEvent?.session_code === 'KONPA'
                      "
                      @click="updatePerson(row, 'late')"
                      >预计迟到</el-button
                    ><el-button
                      v-if="permission('status')"
                      size="small"
                      :disabled="busy || !canMaintainRegistration(currentEvent)"
                      @click="updatePerson(row, 'leave')"
                      >请假</el-button
                    ><el-button
                      v-if="
                        permission('status') &&
                        ['late', 'leave'].includes(row.attendance_status)
                      "
                      size="small"
                      :disabled="busy || !canMaintainRegistration(currentEvent)"
                      @click="updatePerson(row, 'pending')"
                      >恢复待签到</el-button
                    >
                    <div v-if="row.is_team && permission('manage')" class="muted">
                      团队报名：姓名一致可扫码确认本人签到
                    </div>
                    <el-button
                      v-if="permission('manage')"
                      size="small"
                      type="danger"
                      text
                      :disabled="busy || !canMaintainRegistration(currentEvent)"
                      @click="removePerson(row)"
                      >删除报名</el-button
                    >
                  </div>
                </div>
              </template>
            </el-table-column>
            <el-table-column label="姓名" min-width="130">
              <template #default="{ row }">
                <strong>{{ checked(row) ? row.actual_attendee_name || row.name : row.registered_display_name || row.registered_name || row.name }}</strong>
              </template>
            </el-table-column>
            <el-table-column
              :label="
                currentEvent?.activity_type === 'class_meeting'
                  ? '小组'
                  : '现场分组'
              "
              width="105"
              ><template #default="{ row }">{{
                attendanceGroupLabel(row, currentEvent?.activity_type)
              }}</template></el-table-column
            >
            <el-table-column prop="checkin_badge" label="签到标识" width="110">
              <template #default="{ row }">{{ row.checkin_badge || "—" }}</template>
            </el-table-column>
            <el-table-column v-if="hasDinnerTables" prop="dinner_table_num" label="餐桌号" width="90">
              <template #default="{ row }">{{ row.dinner_table_num ?? "—" }}</template>
            </el-table-column>
            <el-table-column v-if="showBatchCheckin" width="52" align="center">
              <template #header>
                <el-checkbox
                  :aria-label="isKonpa ? '全选当前筛选下参加待确认的人员' : '全选当前筛选下可人工签到人员'"
                  :model-value="batchEligible.size > 0 && selectedCheckins.size === batchEligible.size"
                  :indeterminate="selectedCheckins.size > 0 && selectedCheckins.size < batchEligible.size"
                  :disabled="batchDisabled || !batchEligible.size"
                  @change="selectAllCheckins"
                />
              </template>
              <template #default="{ row }">
                <el-checkbox
                  :aria-label="`选择 ${row.registered_display_name || row.registered_name || row.name || '报名人'}`"
                  :model-value="selectedCheckins.has(String(row.registration_id))"
                  :disabled="batchDisabled || !batchEligible.has(String(row.registration_id))"
                  @change="value => selectCheckin(String(row.registration_id), value)"
                />
              </template>
            </el-table-column>
            <el-table-column label="状态" width="100"
              ><template #default="{ row }"
                ><el-tag
                  :type="
                    checked(row)
                      ? 'success'
                      : row.attendance_status === 'leave'
                        ? 'info'
                        : 'warning'
                  "
                  >{{ isKonpa && konpaReviews[row.registration_id]
                    ? (konpaReviews[row.registration_id].status === "CONFIRMED" ? "参加"
                      : konpaReviews[row.registration_id].status === "ABSENT" ? "未参加"
                      : konpaReviews[row.registration_id].choice === true ? "参加（待确认）"
                      : konpaReviews[row.registration_id].choice === false ? "未参加（待确认）" : "未选择")
                    : rowStatus(row) }}</el-tag
                ></template
              ></el-table-column
            >
            <el-table-column
              v-if="permission('manage')"
              label="现场操作"
              :min-width="isKonpa ? 160 : 110"
              ><template #default="{ row }"
                ><template v-if="isKonpa">
                  <template v-if="permission('manage') && konpaReviews[row.registration_id]">
                    <el-button size="small" type="success"
                      :plain="konpaReviews[row.registration_id].choice !== true"
                      :disabled="busy || detailLoading"
                      @click="recordKonpaAttendance(row, true)">参加</el-button>
                    <el-button size="small"
                      :type="konpaReviews[row.registration_id].choice === false ? 'primary' : 'default'"
                      :disabled="busy || detailLoading"
                      @click="recordKonpaAttendance(row, false)">未参加</el-button>
                  </template>
                </template><template v-else-if="!checked(row)">
                  <el-tooltip
                    v-if="permission('manage')"
                    :content="manualCheckinReason(currentEvent, row, busy)"
                    :disabled="!manualCheckinReason(currentEvent, row, busy)"
                    placement="top"
                    ><span
                      ><el-button
                        size="small"
                        type="success"
                        :disabled="
                          Boolean(manualCheckinReason(currentEvent, row, busy))
                        "
                        @click="confirmPerson(row)"
                        >人工签到</el-button
                      ></span
                    ></el-tooltip
                  >
 </template
                ><span v-else class="muted">已签到事实保留</span></template
              ></el-table-column
            >
          </el-table>
          <el-collapse class="notice"
            ><el-collapse-item title="分组签到进度" name="groups"
              ><el-table :data="groupRows"
                ><el-table-column
                  prop="name"
                  :label="stats?.group_type || '分组'" /><el-table-column
                  prop="total"
                  label="报名人数" /><el-table-column
                  prop="checked"
                  label="实际签到人数" /></el-table></el-collapse-item
          ></el-collapse>
        </el-card>
      </el-drawer>
    </template>

    <el-dialog
      v-model="editorVisible"
      :title="meetingSessions.length ? '编辑整场班会时间' : editingId ? '编辑当前签到场次' : '创建活动'"
      width="min(920px, 96vw)"
      top="5vh"
      body-class="attendance-activity-editor-body"
      :close-on-click-modal="false"
    >
      <h3 class="editor-section-title">活动信息</h3>
      <el-form label-position="top" class="editor-grid">
        <el-form-item
          v-if="!meetingSessions.length"
          :label="
            automaticClassName ? '活动名称（自动生成）' : '活动名称（必填）'
          "
          ><el-input
            v-model="editor.event_name"
            maxlength="150"
            :readonly="automaticClassName"
            :placeholder="
              automaticClassName
                ? '选择班级后自动生成，如圆融五班班级学习会'
                : '请输入活动名称'
            "
        /></el-form-item>
        <el-form-item label="活动日期（北京时间）"
          ><el-date-picker
            v-model="editor.event_date"
            value-format="YYYY-MM-DD"
            @change="changeEditorDate"
        /></el-form-item>
        <el-form-item v-if="!meetingSessions.length" label="活动类型"
          ><el-select
            v-model="editor.activity_type"
            :disabled="
              busy ||
              (Boolean(editingId) && editor.activity_type === 'class_meeting')
            "
            ><el-option
              v-for="[value, label] in editorActivityTypes"
              :key="value"
              :value="value"
              :label="label" /></el-select
        ></el-form-item>
        <el-form-item v-if="!meetingSessions.length" label="所属组织 / 分中心（必填）"
          ><el-select v-model="regionId" filterable clearable :disabled="busy"
            ><el-option
              v-for="item in orgOptions"
              :key="item.id"
              :value="item.id"
              :label="item.path || item.name" /></el-select
        ></el-form-item>
        <el-form-item
          v-if="!meetingSessions.length"
          :label="
            editor.activity_type === 'group_meeting'
              ? '所属小组'
              : editor.activity_type === 'class_meeting'
                ? '所属班级（必选）'
                : '所属班级（可选）'
          "
          ><el-select
            v-model="rosterOptionId"
            filterable
            clearable
            :disabled="busy || !regionId"
            :placeholder="
              regionId ? '请选择所属班级或小组' : '请先选择所属组织 / 分中心'
            "
            no-data-text="该组织下暂无可选班级或小组"
            ><el-option
              v-for="item in rosterOptions"
              :key="item.id"
              :value="item.id"
              :label="
                item.path ||
                [item.center, item.class_name, item.name]
                  .filter(Boolean)
                  .join(' / ')
              " /></el-select
        ></el-form-item>
      </el-form>
      <h3 class="editor-section-title">场次时间</h3>
      <template v-if="meetingSessions.length">
        <div v-for="session in meetingSessions" :key="session.event_id" class="session-editor">
          <h3>{{ session.session_name || session.name }}</h3>
          <el-form inline label-position="top">
            <el-form-item
              v-for="[field, label] in meetingTimeFields.filter(([key]) =>
                session.session_code !== 'KONPA' || key.startsWith('scheduled_')
              )"
              :key="field"
              :label="label"
            >
              <el-date-picker
                v-model="meetingTimes[session.event_id][field]"
                type="datetime"
                value-format="YYYY-MM-DDTHH:mm"
              />
            </el-form-item>
          </el-form>
        </div>
      </template>
      <template v-else-if="!editingId && editor.activity_type === 'class_meeting'">
        <el-alert
          title="统一创建一场班级学习会，关联上午、下午签到与空巴出席记录。空巴时段用于出席统计、计分及确认截止时间；名单从所选班级读取。"
          type="info"
          :closable="false"
          class="notice"
        />
        <div class="actions notice">
          <el-button
            v-if="permission('import')"
            :disabled="busy || !rosterOptionId"
            @click="readRoster"
            >读取班级可信名单</el-button
          ><span>已读取 {{ rosterMembers.length }} 人</span>
        </div>
        <div
          v-for="session in sessionPrefixes"
          :key="session.code"
          class="session-editor"
        >
          <h3>{{ session.label }}</h3>
          <el-form inline label-position="top"
            ><el-form-item
              v-for="[key, label] in (session.code === 'KONPA' ? [
                ['scheduled_start', '正式开始'],
                ['scheduled_end', '正式结束']
              ] : [
                ['checkin_start', '签到开放'],
                ['scheduled_start', '正式开始'],
                ['checkin_end', '签到截止'],
                ['scheduled_end', '正式结束']
              ])"
              :key="key"
              :label="label"
              ><el-date-picker
                v-model="sessionTimes[`${session.prefix}_${key}`]"
                type="datetime"
                value-format="YYYY-MM-DDTHH:mm"
                style="width: 195px" /></el-form-item
          ></el-form>
        </div>
      </template>
      <el-form v-else label-position="top" class="editor-grid"
        ><el-form-item v-if="currentEvent?.session_code !== 'KONPA'" label="签到开放"
          ><el-date-picker
            v-model="editor.checkin_start_at"
            type="datetime"
            value-format="YYYY-MM-DDTHH:mm" /></el-form-item
        ><el-form-item v-if="currentEvent?.session_code !== 'KONPA'" label="签到截止"
          ><el-date-picker
            v-model="editor.checkin_end_at"
            type="datetime"
            value-format="YYYY-MM-DDTHH:mm" /></el-form-item
        ><el-form-item label="正式开始（选填）"
          ><el-date-picker
            v-model="editor.scheduled_start_at"
            type="datetime"
            value-format="YYYY-MM-DDTHH:mm" /></el-form-item
        ><el-form-item label="正式结束（选填）"
          ><el-date-picker
            v-model="editor.scheduled_end_at"
            type="datetime"
            value-format="YYYY-MM-DDTHH:mm" /></el-form-item
      ></el-form>
      <section
        v-if="!editingId && editor.activity_type !== 'class_meeting'"
        class="notice"
      >
        <h3 class="editor-section-title">报名名单核对</h3>
        <p class="muted">
          选择 Excel
          报名表，核对名单后保存活动。表格需包含姓名，联系方式、公司、班级等可选；重复报名名额会分别保留。
        </p>
        <input
          type="file"
          accept=".xls,.xlsx"
          aria-label="上传活动报名表格"
          :disabled="busy || !permission('import')"
          @change="readCreationFile"
        />
        <p v-if="creationFilename">
          {{ creationFilename }} · {{ creationAttendees.length }} 个报名名额
        </p>
        <AttendanceImportSummary
          v-if="creationColumns && creationQuality"
          :header-row="creationHeaderRow"
          :columns="creationColumns"
          :quality="creationQuality"
          :activity-type="editor.activity_type"
        />
        <el-table
          v-if="creationAttendees.length"
          :data="creationAttendees.slice(0, 20)"
          max-height="220"
        >
          <el-table-column prop="name" label="姓名" /><el-table-column
            prop="company"
            label="公司"
          /><el-table-column prop="center" label="分中心" />
          <el-table-column prop="class_name" label="班级" />
          <el-table-column
            :label="
              editor.activity_type === 'class_meeting' ? '小组' : '现场分组'
            "
            ><template #default="{ row }">{{
              attendanceGroupLabel(row, editor.activity_type)
            }}</template></el-table-column
          >
          <el-table-column v-if="(creationColumns?.checkin_badge ?? -1) >= 0" prop="checkin_badge" label="签到标识">
            <template #default="{ row }">{{ row.checkin_badge || "—" }}</template>
          </el-table-column>
          <el-table-column v-if="creationQuality?.valid_dinner_table_count" prop="dinner_table_num" label="餐桌号">
            <template #default="{ row }">{{ row.dinner_table_num ?? "—" }}</template>
          </el-table-column>
        </el-table>
        <el-button
          :loading="busy"
          :disabled="!creationAttendees.length || !permission('import')"
          @click="previewCreation"
          >核对报名表预览</el-button
        >
        <el-alert
          v-if="creationPreview"
          title="报名表预览通过，可以保存活动；修改活动信息或更换表格后请重新核对。"
          type="success"
          :closable="false"
          class="notice"
        />
        <el-alert
          v-if="!permission('import')"
          title="当前账号没有导入报名名单的权限，请联系管理员。"
          type="warning"
          :closable="false"
        />
      </section>
      <el-alert
        v-if="error"
        :title="error"
        type="error"
        show-icon
        :closable="false"
        class="notice"
      />
      <el-alert
        v-if="editingId"
        title="已开始或已有签到的活动不能变更组织与时间。服务端会校验当前活动状态，保存失败时请按提示处理。"
        type="info"
        :closable="false"
      />
      <template #footer
        ><el-button @click="editorVisible = false">取消</el-button
        ><el-button
          type="primary"
          :loading="busy"
          :disabled="
            !editingId &&
            (editor.activity_type === 'class_meeting'
              ? !rosterMembers.length
              : !creationPreview || !permission('import'))
          "
          @click="saveEditor"
          >{{
            !editingId && editor.activity_type === "class_meeting"
              ? "创建班级学习会"
              : "保存活动"
          }}</el-button
        ></template
      >
    </el-dialog>

    <el-dialog
      v-model="importVisible"
      title="Excel 追加报名名单"
      width="min(720px, 96vw)"
      :close-on-click-modal="false"
    >
      <el-alert
        title="追加当前场次的报名名额，保留已有报名和签到事实。班级、小组正式成员以可信组织 ID 为准；Excel 适用于课程、外部活动和临时报名。"
        type="info"
        :closable="false"
        class="notice"
      />
      <input
        type="file"
        accept=".xls,.xlsx"
        aria-label="选择 Excel 报名表"
        :disabled="busy"
        @change="readFile"
      />
      <p v-if="importFilename">
        {{ importFilename }} · 表头第 {{ importHeaderRow }} 行 ·
        {{ importAttendees.length }} 个报名名额
      </p>
      <AttendanceImportSummary
        v-if="importColumns && importQuality"
        :header-row="importHeaderRow"
        :columns="importColumns"
        :quality="importQuality"
        :activity-type="currentEvent?.activity_type"
      />
      <el-table
        v-if="importAttendees.length"
        :data="importAttendees.slice(0, 20)"
        max-height="290"
        ><el-table-column prop="name" label="姓名" /><el-table-column
          prop="company"
          label="公司" /><el-table-column
          prop="center"
          label="分中心" /><el-table-column prop="class_name" label="班级" />
        <el-table-column
          :label="
            currentEvent?.activity_type === 'class_meeting'
              ? '小组'
              : '现场分组'
          "
          ><template #default="{ row }">{{
            attendanceGroupLabel(row, currentEvent?.activity_type)
          }}</template></el-table-column
        >
        <el-table-column v-if="(importColumns?.checkin_badge ?? -1) >= 0" prop="checkin_badge" label="签到标识">
          <template #default="{ row }">{{ row.checkin_badge || "—" }}</template>
        </el-table-column>
        <el-table-column v-if="importQuality?.valid_dinner_table_count" prop="dinner_table_num" label="餐桌号">
          <template #default="{ row }">{{ row.dinner_table_num ?? "—" }}</template>
        </el-table-column>
      </el-table>
      <el-alert
        v-if="preview"
        :title="`预览通过：将追加 ${preview.added ?? preview.added_count ?? importAttendees.length} 个报名名额，追加后共 ${preview.new_total ?? importAttendees.length} 个名额。已有签到事实保留。`"
        type="success"
        :closable="false"
        class="notice"
      />
      <template #footer
        ><el-button @click="importVisible = false">取消</el-button
        ><el-button
          :loading="busy"
          :disabled="!importAttendees.length"
          @click="previewImport"
          >核对导入预览</el-button
        ><el-button
          type="primary"
          :loading="busy"
          :disabled="!preview"
          @click="applyImport"
          >确认追加名单</el-button
        ></template
      >
    </el-dialog>

    <el-dialog
      v-model="rosterReconciliationVisible"
      title="班级名单对账"
      width="min(720px, 96vw)"
    >
      <template v-if="rosterReconciliation">
        <div class="summary">
          <el-statistic
            title="当前有效成员"
            :value="rosterReconciliation.current_effective_count || 0"
          /><el-statistic
            title="活动名单快照"
            :value="rosterReconciliation.activity_roster_count || 0"
          /><el-statistic
            title="初始名单快照"
            :value="rosterReconciliation.initial_snapshot_count || 0"
          />
        </div>
        <h3>当前组织新增、尚未进入本活动名单</h3>
        <el-table :data="rosterReconciliation.additions || []"
          ><el-table-column prop="name" label="姓名" /><el-table-column
            prop="member_code"
            label="学员编号"
        /></el-table>
        <h3 class="notice">活动快照中保留、当前已不在有效班级名册</h3>
        <el-table :data="rosterReconciliation.no_longer_current || []"
          ><el-table-column prop="name" label="姓名" /><el-table-column
            prop="member_code"
            label="学员编号"
        /></el-table>
        <el-alert
          :title="
            rosterReconciliation.can_sync
              ? `可增补至：${(rosterReconciliation.sync_target_sessions || []).map(item => sessionName(item)).join('、')}。已有记录保留。`
              : '当前场次已开始或结束，保留名单快照。'
          "
          type="info"
          :closable="false"
          class="notice"
        />
      </template>
      <template #footer
        ><el-button @click="rosterReconciliationVisible = false">关闭</el-button
        ><el-button
          v-if="permission('import')"
          type="primary"
          :disabled="
            busy ||
            !rosterReconciliation?.can_sync ||
            rosterReconciliation?.roster_quality?.passed === false
          "
          @click="
            syncRoster();
            rosterReconciliationVisible = false;
          "
          >仅增补未开始场次</el-button
        ></template
      >
    </el-dialog>

    <el-dialog
      v-model="manualVisible"
      title="新增临时报名"
      width="min(620px, 96vw)"
      :close-on-click-modal="false"
      ><el-form label-position="top" class="editor-grid"
        ><el-form-item label="姓名（必填）"
          ><el-input v-model="manual.name" /></el-form-item
        ><el-form-item label="联系方式（选填）"
          ><el-input v-model="manual.phone" autocomplete="off" /></el-form-item
        ><el-form-item label="公司"
          ><el-input v-model="manual.company" /></el-form-item
        ><el-form-item label="分中心（展示信息）"
          ><el-input v-model="manual.center" /></el-form-item
        ><el-form-item label="原班级（展示信息）"
          ><el-input v-model="manual.class_name" /></el-form-item
        ><el-form-item label="小组（展示信息）"
          ><el-input v-model="manual.group_name" /></el-form-item></el-form
      ><el-alert
        title="临时信息不修改学员组织关系。正式学员优先使用可信名单；特殊来宾保留兼容签到能力。"
        type="info"
        :closable="false"
      /><template #footer
        ><el-button @click="manualVisible = false">取消</el-button
        ><el-button type="primary" :loading="busy" @click="saveManual"
          >新增报名</el-button
        ></template
      ></el-dialog
    >

    <el-dialog
      v-model="codeVisible"
      :title="
        codeKind === 'common' ? '通用签到小程序码' : '当前场次专属小程序码'
      "
      width="min(520px, 96vw)"
      :close-on-click-modal="false"
      ><el-alert
        v-if="codeError"
        :title="codeError"
        type="error"
        show-icon
        :closable="false"
        class="notice"
      />
      <h3>
        {{
          codeKind === "common" ? "打印一次，重复使用" : eventName(codeEvent)
        }}
      </h3>
      <dl v-if="codeKind === 'session'" class="code-session">
        <div><dt>活动日期</dt><dd>{{ codeEvent?.event_date }}</dd></div>
        <div><dt>签到场次</dt><dd>{{ sessionName(codeEvent) }}</dd></div>
        <div class="code-hours"><dt>签到开放时间（北京时间）</dt><dd>{{ timeLabel(codeEvent?.checkin_start_at) }} 至 {{ timeLabel(codeEvent?.checkin_end_at) }}</dd></div>
      </dl>
      <el-alert
        v-if="codeKind === 'common'"
        title="扫码进入当前开放活动；仅一场开放时直接进入，多场时先选择。仍需匹配本场报名，每个场次独立签到。通用码不随活动更换而失效。"
        type="success"
        :closable="false"
        class="notice"
      />
      <el-radio-group v-model="codeVersion" :disabled="busy"
        ><el-radio-button value="develop">开发版验收</el-radio-button
        ><el-radio-button value="trial">体验版验收</el-radio-button
        ><el-radio-button value="release"
          >正式版</el-radio-button
        ></el-radio-group
      ><el-alert
        :title="
          codeVersion === 'develop'
            ? codeKind === 'common'
              ? '开发版码仅供小程序开发成员验收。对外长期使用请选择正式版。'
              : '开发版码仅供当前小程序开发成员验收；每个场次请分别生成。'
            : codeVersion === 'trial'
              ? codeKind === 'common'
                ? '体验版码仅供已配置的体验成员验收。对外长期使用请选择正式版。'
                : '体验版码仅供已配置的体验成员验收；每个场次请分别生成。'
              : '正式版需要签到页面已审核发布；生成后仅下载预览，由授权人员安排现场投放。'
        "
        type="info"
        :closable="false"
        class="notice"
      />
      <div v-loading="busy" class="code-preview">
        <img
          v-if="codeImage"
          :src="codeImage"
          :alt="
            codeKind === 'common'
              ? '通用签到小程序码'
              : `${eventName(codeEvent)} ${sessionName(codeEvent)} 签到小程序码`
          "
        /><el-empty v-else description="点击生成当前版本签到码" />
      </div>
      <template #footer
        ><el-button :disabled="busy" @click="createCode">{{
          code ? "重新生成" : "生成签到码"
        }}</el-button
        ><el-button
          type="primary"
          :disabled="!codeImage || busy"
          @click="downloadCode"
          >{{
            codeKind === "common" ? "下载通用签到码" : "下载当前场次小程序码"
          }}</el-button
        ></template
      ></el-dialog
    >
  </div>
</template>

<style scoped>
.checkin-management {
  padding: 18px;
}
.heading {
  display: flex;
  justify-content: space-between;
  gap: 16px;
  align-items: center;
  margin-bottom: 16px;
}
h1 {
  font-size: 24px;
  font-weight: 650;
}
h2 {
  font-size: 20px;
  font-weight: 600;
}
h3 {
  font-weight: 600;
  margin-bottom: 10px;
}
.heading p,
.muted {
  color: var(--el-text-color-regular);
  font-size: 13px;
}
.actions,
.session-picker {
  display: flex;
  gap: 8px;
  align-items: center;
  flex-wrap: wrap;
}
.actions .el-button + .el-button,
.session-picker .el-button + .el-button {
  margin-left: 0;
}
.notice {
  margin-top: 16px;
  margin-bottom: 16px;
}
.summary {
  display: grid;
  grid-template-columns: repeat(6, minmax(100px, 1fr));
  gap: 14px;
  padding: 20px 0;
}
.summary-focus :deep(.el-statistic__number) { color: var(--el-color-primary); font-weight: 700; }
.summary :deep(.el-statistic__head) { color: var(--el-text-color-regular); }
.pagination {
  display: flex;
  justify-content: flex-end;
  gap: 12px;
  align-items: center;
  margin-top: 16px;
}
.editor-grid {
  display: grid;
  grid-template-columns: 1fr 1fr;
  column-gap: 20px;
}
.editor-section-title { margin: 14px 0; padding-bottom: 8px; border-bottom: 1px solid var(--el-border-color); }
:global(.attendance-activity-editor-body) {
  max-height: calc(85vh - 140px);
  overflow-y: auto;
}
.editor-grid :deep(.el-select),
.editor-grid :deep(.el-date-editor) {
  width: 100%;
}
.session-editor {
  padding: 15px 0;
  border-top: 1px solid var(--el-border-color-lighter);
}
.people-search {
  max-width: 480px;
  margin-bottom: 12px;
}
.code-preview {
  min-height: 280px;
  display: flex;
  justify-content: center;
  align-items: center;
  padding-top: 16px;
}
.code-preview img {
  width: min(280px, 100%);
  aspect-ratio: 1;
  object-fit: contain;
}
.person-details { padding: 14px 18px; background: var(--el-fill-color-light); }
.person-details dl, .code-session {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(150px, 1fr));
  gap: 12px;
  margin: 0 0 12px;
}
.person-details dt, .code-session dt { font-size: 13px; color: var(--el-text-color-regular); }
.person-details dd, .code-session dd { margin: 3px 0 0; overflow-wrap: anywhere; font-weight: 600; }
.code-session { padding: 14px; border-radius: 10px; background: var(--el-fill-color-light); }
.code-hours { grid-column: 1 / -1; }
.more-actions summary { cursor: pointer; padding: 6px 8px; color: var(--el-text-color-primary); }
.more-actions .el-button { margin-top: 6px; }
.attendance-workspace :deep(.el-table th) { color: var(--el-text-color-regular); }
@media (max-width: 900px) {
  .summary {
    grid-template-columns: repeat(3, 1fr);
  }
  .heading {
    flex-direction: column;
    align-items: flex-start;
  }
}
@media (max-width: 600px) {
  .editor-grid {
    grid-template-columns: 1fr;
  }
  .checkin-management {
    padding: 10px;
  }
  .summary {
    grid-template-columns: repeat(2, 1fr);
  }
}
</style>
