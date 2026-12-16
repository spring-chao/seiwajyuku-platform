<script setup lang="ts">
import { computed, onMounted, reactive, ref, watch } from "vue";
import dayjs from "dayjs";
import { activityTypeLabel, activitySessionLabel, registrationCount, isClassMeeting } from "@/utils/business-labels.mjs";
import { activityCenter, filterActivitySessions, groupActivitySessions } from "@/utils/activity-list.mjs";
import { chinaTimestampDate, chinaTime } from "@/utils/business-date";
import { ElMessage, ElMessageBox } from "element-plus";
import { useUserStoreHook } from "@/store/modules/user";
import { manageAttendance } from "@/api/attendance-management";
import { hasPerms } from "@/utils/auth";
import {
  getAttendanceActivityRows,
  getMemberOrgCatalog,
  type MemberOrgCatalog,
  deleteAttendanceEventGroup,
  makeupAttendance,
  confirmAttendance,
  getAttendanceEventGroupDetail,
  getAttendanceRecords,
  downloadAttendanceRecords,
  type AttendanceActivityRow,
  type AttendanceEventGroupDetail,
  type AttendanceClassParticipation,
  type AttendanceRecord
} from "@/api/seiwajyuku";

defineOptions({ name: "ActivityRecords" });
const props = defineProps<{ review?: { group: string; date: string; sessionIds: string[] } }>();

const loading = ref(false);
const deletingGroupId = ref<number | null>(null);
const canDeleteActivity = computed(() =>
  ["attendance:manage", "attendance:view"].every(permission =>
    useUserStoreHook().permissions.includes(permission)
  )
);

async function deleteActivity(row: any) {
  if (deletingGroupId.value !== null) return;
  if (!Number.isInteger(row.id)) return;
  deletingGroupId.value = row.id;
  const related = row.sessions || [];
  try {
    try {
      await ElMessageBox.confirm(
      `请确认“${row.title || "未命名活动"}”是测试或无效活动。${related.length > 1 ? `该活动的 ${related.length} 个场次将一起删除。` : ""}删除后活动及测试签到不再显示在活动列表、签到候选和个人参与记录中。已结算学分或人工裁定的活动需先复核。`,
      "删除测试或无效活动", { type: "warning", confirmButtonText: "确认是测试活动并删除", cancelButtonText: "取消" }
      );
    } catch {
      return;
    }
    await deleteAttendanceEventGroup(row.id, row.title || "");
    ElMessage.success("活动已删除");
    await load();
  } finally {
    deletingGroupId.value = null;
  }
}
const dateRange = ref<[string, string] | null>([
  dayjs().startOf("month").format("YYYY-MM-DD"), dayjs().endOf("month").format("YYYY-MM-DD")
]);
const filters = reactive({ center_id: "", class_id: "", activity_type: "" });
const rows = ref<AttendanceActivityRow[]>([]);
const catalog = ref<MemberOrgCatalog | null>(null);
const organizations = computed(() => catalog.value ? [
  ...catalog.value.units, ...catalog.value.shukus, ...catalog.value.management_units, ...catalog.value.classes, ...catalog.value.groups
] : []);
const centers = computed(() => {
  const items = new Map<string, { id: string; name: string }>();
  for (const row of rows.value) {
    const center = activityCenter(row, organizations.value);
    items.set(center.id, center);
  }
  return [...items.values()].sort((a, b) => a.name.localeCompare(b.name, "zh-CN"));
});
const classes = computed(() => {
  const items = new Map<string, { id: string; name: string }>();
  for (const row of rows.value) {
    if (filters.center_id && activityCenter(row, organizations.value).id !== filters.center_id) continue;
    const id = row.study_org_unit_id || (row.org_unit_type === "CLASS" ? row.org_unit_id : "");
    if (id) items.set(id, { id, name: row.class_name || row.org_name });
  }
  return [...items.values()].sort((a, b) => a.name.localeCompare(b.name, "zh-CN"));
});
watch(() => filters.center_id, () => { filters.class_id = ""; });
const activityTypes = computed(() => [...new Set(rows.value.map(row => row.activity_type))].sort());
const detailVisible = ref(false);
const detailLoading = ref(false);
const detailSessionId = ref(0);
const detailDisplayTitle = ref("");
const downloadingRecords = ref(false);
const detail = ref<AttendanceEventGroupDetail | null>(null);
const detailRecords = ref<AttendanceRecord[]>([]);
const konpaSession = computed(() => detail.value?.sessions.find(
  item => ["KONPA", "KONPAI", "EVENING"].includes(String(item.session_code).toUpperCase())
));
const konpaIntent = ref<number | null>(null);
const konpaCount = computed(() => detail.value?.group.konpa_onsite_count ?? konpaSession.value?.present_count);
const savingAttendance = ref(false);
const makeupVisible = ref(false);
const makeupRecord = ref<AttendanceRecord | null>(null);
const makeupTime = ref("");
const makeupReason = ref("");
const confirmationLabel = computed(() => {
  const state = detail.value?.confirmation;
  if (state?.facts_changed) return "最终确认后签到数据有变化，请由学分管理员核查";
  if (!state?.confirmed) return "待最终确认；2026年11月起的班会确认后自动结算学分";
  if (state.settlement_status === "POSTED") return "签到已确认，班会学分已入账";
  if (state.settlement_status === "PENDING_ENABLEMENT") return "签到已确认，等待正式学分结算开启后再次确认入账";
  return "签到已确认；11月以前的活动不自动入账学分";
});

function canMakeup(row: AttendanceRecord) {
  return hasPerms("attendance:adjudicate") && !detail.value?.confirmation?.confirmed &&
    row.attendance_status === "ABSENT" && row.member_id && row.event_date.slice(0, 7) === dayjs().format("YYYY-MM");
}

function openMakeup(row: AttendanceRecord) {
  makeupRecord.value = row;
  makeupTime.value = "";
  makeupReason.value = "";
  makeupVisible.value = true;
}

async function refreshDetail() {
  if (!detail.value) return;
  await openActivityDetail({ id: detail.value.group.id, session_id: detailSessionId.value, display_title: detailDisplayTitle.value });
  await load();
}

async function saveMakeup() {
  if (!makeupRecord.value || !makeupTime.value || makeupReason.value.trim().length < 4) {
    ElMessage.warning("请填写实际到场时间和至少4字的补签原因");
    return;
  }
  savingAttendance.value = true;
  try {
    await makeupAttendance(makeupRecord.value.id, {
      occurred_at: dayjs(makeupTime.value).toISOString(), reason: makeupReason.value.trim()
    });
    makeupVisible.value = false;
    ElMessage.success("补签已保存，迟到和积分已按实际到场时间更新");
    await refreshDetail();
  } finally { savingAttendance.value = false; }
}

async function finalizeAttendance() {
  if (!detail.value) return;
  const groupId = detail.value.group.id;
  const fingerprint = detail.value.confirmation?.review_fingerprint;
  if (!fingerprint || savingAttendance.value) return;
  try {
    const { value } = await ElMessageBox.prompt(
      "请核对全部场次和缺席人员。最终确认后不能继续人工修改；11月起的班会将按现有规则结算学分。请输入核对说明。",
      "最终确认签到", { inputValidator: value => value?.trim().length >= 4 || "请输入至少4字的核对说明" }
    );
    savingAttendance.value = true;
    const response = await confirmAttendance(groupId, value.trim(), fingerprint);
    ElMessage.success(response.data.settlement_status === "POSTED" ? "签到已确认，学分已入账" : "签到已确认");
    await refreshDetail();
  } catch (error) {
    if (error !== "cancel" && error !== "close") throw error;
  } finally { savingAttendance.value = false; }
}
const detailClassBreakdown = computed<AttendanceClassParticipation[]>(() =>
  detail.value?.class_breakdown || []
);
const detailSummary = computed<any>(() => {
  if (!detail.value) return null;
  if (isClassMeeting(detail.value.group.activity_type)) return { ...detail.value.group,
    registration_count: detail.value.group.overall_registration_count ?? null,
    present_count: detail.value.group.overall_present_count ?? null };
  const session = detail.value.sessions.find(
    session => session.id === detailSessionId.value
  );
  return session ? { ...detail.value.group, ...session } : detail.value.group;
});
function participationScope(row: any) {
  const activityType = String(row.activity_type || "").toUpperCase();
  if (activityType.includes("REPORT") || activityType.startsWith("CENTER_")) {
    return "REGION" as const;
  }
  if (row.study_org_unit_id) return "CLASS" as const;
  if (row.org_unit_type === "REGIONAL_CENTER") return "REGION" as const;
  return "NONE" as const;
}

function participationScopeLabel(row: any) {
  const scope = participationScope(row);
  return scope === "CLASS" ? "本班" : scope === "REGION" ? "分中心" : "未配置";
}

function participationRosterCount(row: any) {
  return participationScope(row) === "CLASS"
    ? row.class_member_count
    : participationScope(row) === "REGION"
      ? row.region_member_count
      : 0;
}

function participationPresentCount(row: any) {
  return participationScope(row) === "NONE" ? 0 : row.present_count;
}

function participationRateValue(row: any) {
  const roster = participationRosterCount(row);
  return roster > 0 ? (participationPresentCount(row) / roster) * 100 : null;
}

function detailParticipationRoster(session: any) {
  return detail.value && participationScope(detail.value.group) === "REGION"
    ? session.region_member_count
    : session.class_member_count;
}

function detailParticipationPresent(session: any) {
  return detail.value && participationScope(detail.value.group) !== "NONE"
    ? session.present_count
    : 0;
}

const visibleSessionRows = computed(() => filterActivitySessions(rows.value, filters, organizations.value));
const visibleRows = computed(() => groupActivitySessions(visibleSessionRows.value));
const totalEligible = computed<number | null>(() => {
  const counts = visibleRows.value.map(item => registrationCount(item));
  return counts.some(count => count === null) ? null : counts.reduce((sum, count) => sum + (count || 0), 0);
});
const totalCompleted = computed<number | null>(() => {
  const counts = visibleRows.value.map(item => item.present_count);
  return counts.some(count => count === null) ? null : counts.reduce((sum, count) => sum + count, 0);
});
function overallRate(row: any) {
  return typeof row.overall_participation_rate === "number" ? `${row.overall_participation_rate.toFixed(1)}%` : "—";
}
const visibleDetailSessions = computed(() => detail.value?.sessions.filter(session =>
  detailSessionId.value === 0 || session.id === detailSessionId.value) || []);
const visibleDetailRecords = computed(() => detailRecords.value.filter(record =>
  detailSessionId.value === 0 || record.attendance_session_id === detailSessionId.value));
function resetFilters() {
  filters.center_id = ""; filters.class_id = ""; filters.activity_type = "";
  dateRange.value = [dayjs().startOf("month").format("YYYY-MM-DD"), dayjs().endOf("month").format("YYYY-MM-DD")];
  void load();
}
const activityStatusLabels: Record<string, string> = {
  ACTIVE: "正常",
  INACTIVE: "已停用",
  CANCELLED: "已取消",
  CLOSED: "已结束",
  DRAFT: "草稿"
};

function activityStatusLabel(status: string) {
  return activityStatusLabels[status?.toUpperCase()] || "待核对";
}

const attendanceStatusLabels: Record<string, string> = {
  PRESENT: "已签到",
  MANUAL_PRESENT: "人工确认",
  ABSENT: "未签到",
  LEAVE: "请假",
  INVALIDATED: "已作废",
  UNMATCHED: "待匹配"
};

const participantTypeLabels: Record<string, string> = {
  MEMBER: "学员",
  GUEST: "嘉宾",
  OBSERVER: "旁听"
};

function attendanceStatusLabel(status: string) {
  return attendanceStatusLabels[status?.toUpperCase()] || "待核对";
}

function participantTypeLabel(type: string) {
  return participantTypeLabels[type?.toUpperCase()] || "其他参加人";
}

function recordAttendanceRate(present: number, total: number | null) {
  return total !== null && total > 0 ? `${((present / total) * 100).toFixed(1)}%` : "—";
}

function participationRate(present: number, roster: number) {
  return roster > 0 ? `${((present / roster) * 100).toFixed(1)}%` : "—";
}

function formatDateTime(value?: string | null) {
  return value ? `${chinaTimestampDate(value).slice(5)} ${chinaTime(value)}` : "—";
}

function checkedAtLabel(row: Pick<AttendanceRecord, "checked_at" | "checked_at_review_status">) {
  return row.checked_at_review_status === "TIME_BEFORE_CHECKIN_START"
    ? "待核对"
    : formatDateTime(row.checked_at);
}

function attendanceFlagLabel(value?: number | null, finalPoints?: number | string | null) {
  if (finalPoints === null || finalPoints === undefined) return "—";
  return Number(value) ? "是" : "否";
}

function attendancePointsLabel(value?: number | string | null) {
  return value === null || value === undefined ? "—" : String(value);
}

let loadRequest = 0;
async function load() {
  const request = ++loadRequest;
  loading.value = true;
  try {
    const [eventResponse, catalogResponse] = await Promise.all([
      getAttendanceActivityRows({ date_from: dateRange.value?.[0], date_to: dateRange.value?.[1] }),
      getMemberOrgCatalog()
    ]);
    if (request !== loadRequest) return;
    rows.value = eventResponse.data;
    catalog.value = catalogResponse.data;
  } catch {
    if (request === loadRequest) { rows.value = []; ElMessage.error("活动加载失败，请重试查询"); }
  } finally {
    if (request === loadRequest) loading.value = false;
  }
}

onMounted(load);

watch(() => props.review, async (target, _previous, onCleanup) => {
  if (!target) return;
  let cancelled = false;
  onCleanup(() => { cancelled = true; });
  try {
    const { data } = await getAttendanceActivityRows({
      date_from: target.date, date_to: target.date, external_group_id: target.group
    });
    if (cancelled) return;
    const matched = data.filter(row =>
      row.source_key === "signin" && row.external_group_id === target.group && isClassMeeting(row.activity_type)
    );
    const exact = groupActivitySessions(matched);
    const found = new Set(matched.map(row => row.external_session_id));
    if (exact.length !== 1 || found.size !== target.sessionIds.length || !target.sessionIds.every(id => found.has(id))) {
      ElMessage.warning("该班会签到明细尚未同步或不在当前权限范围，请稍后重试");
      return;
    }
    await openActivityDetail(exact[0]);
  } catch {
    if (!cancelled) ElMessage.error("读取本场签到明细失败，请重试");
  }
}, { immediate: true });

let detailRequest = 0;
async function openActivityDetail(row: any) {
  const request = ++detailRequest;
  detailVisible.value = true;
  detailLoading.value = true;
  detail.value = null;
  konpaIntent.value = null;
  detailRecords.value = [];
  detailSessionId.value = 0;
  detailDisplayTitle.value = row.display_title || row.title || "未命名活动";
  try {
    const [detailResponse, recordsResponse] = await Promise.all([
      getAttendanceEventGroupDetail(row.id),
      getAttendanceRecords(row.id)
    ]);
    if (request !== detailRequest) return;
    detail.value = detailResponse.data;
    const refreshed = detailResponse.data.group;
    rows.value = rows.value.map(item => item.id === refreshed.id ? { ...item, ...Object.fromEntries(Object.entries(refreshed).filter(([key]) => key.startsWith("overall_"))) } : item);
    detailRecords.value = recordsResponse.data;
    const evening = konpaSession.value?.external_session_id;
    if (refreshed.source_key === "signin" && evening && hasPerms("attendance:view")) {
      void manageAttendance("konpa_list", { event_id: evening }).then(result => {
        if (request === detailRequest && Array.isArray(result.rows)) {
          konpaIntent.value = result.rows.filter(item => item.afternoon_choice === true).length;
        }
      }).catch(() => { /* Keep actual attendance visible if intentions are unavailable. */ });
    }
  } catch {
    if (request === detailRequest) ElMessage.error("活动明细加载失败，请关闭后重试");
  } finally {
    if (request === detailRequest) detailLoading.value = false;
  }
}

async function downloadDetailRecords() {
  if (!detail.value) return;
  if (detail.value.group.source_key === "signin" && !hasPerms("attendance:export")) { ElMessage.warning("需要活动签到导出权限，请在员工管理中按现有范围授权活动签到运营能力"); return; }
  downloadingRecords.value = true;
  try {
    const response = await downloadAttendanceRecords(
      detail.value.group.id,
      detailSessionId.value || undefined
    );
    const blob = response instanceof Blob
      ? response
      : new Blob([response], {
          type: "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
        });
    const url = URL.createObjectURL(blob);
    const anchor = document.createElement("a");
    anchor.href = url;
    anchor.download = `签到明细-${detail.value.group.event_date}${detailSessionId.value ? `-${detailSessionId.value}` : "-全部场次"}.xlsx`;
    document.body.appendChild(anchor);
    anchor.click();
    anchor.remove();
    URL.revokeObjectURL(url);
    ElMessage.success("签到明细 Excel 已下载");
  } finally {
    downloadingRecords.value = false;
  }
}
</script>

<template>
  <div class="activity-page" v-loading="loading">
    <section class="page-head">
      <div>
        <p>管理视图</p>
        <h1>活动与签到记录</h1>
        <span>查看活动、场次及签到记录。</span>
      </div>
    </section>
    <el-card shadow="never" class="filter-card">
      <div class="activity-filters">
        <el-select v-model="filters.center_id" clearable filterable placeholder="全部分中心" aria-label="分中心筛选">
          <el-option v-for="item in centers" :key="item.id" :label="item.name" :value="item.id" />
        </el-select>
        <el-select v-model="filters.class_id" clearable filterable placeholder="全部班级" aria-label="班级筛选">
          <el-option v-for="item in classes" :key="item.id" :label="item.name" :value="item.id" />
        </el-select>
        <el-select v-model="filters.activity_type" clearable placeholder="全部活动类型" aria-label="活动类型筛选">
          <el-option v-for="type in activityTypes" :key="type" :label="activityTypeLabel(type)" :value="type" />
        </el-select>
        <el-date-picker v-model="dateRange" type="daterange" value-format="YYYY-MM-DD"
          start-placeholder="开始日期" end-placeholder="结束日期" aria-label="活动日期范围" />
        <el-button type="primary" :loading="loading" @click="load">查询</el-button>
        <el-button @click="resetFilters">重置</el-button>
      </div>
    </el-card>

    <section class="summary">
      <el-statistic title="活动数" :value="visibleRows.length" />
      <el-statistic title="扫码场次数" :value="visibleSessionRows.length" />
      <el-statistic title="报名合计" :value="totalEligible ?? 0" :formatter="() => totalEligible === null ? '待核实' : String(totalEligible)" />
      <el-statistic title="已签到合计" :value="totalCompleted ?? 0" :formatter="() => totalCompleted === null ? '待核实' : String(totalCompleted)" />
    </section>

    <el-card shadow="never">
      <div class="rate-definition">
        每行显示一场活动。班级会报名人数按本班当前在册人数计一次；上午、下午有效签到按身份去重，计入本班在册学员，以及正式为本班服务的跨班班主任、副班主任、辅导员。空巴、其他跨班人员和嘉宾不计入整体参会率，保留在明细中。整体参会率＝上述去重人数÷本班人数。
      </div>
      <el-table :data="visibleRows" row-key="id" stripe class="activity-table">
        <el-table-column prop="event_date" label="活动日期" min-width="130" />
        <el-table-column label="活动" min-width="220">
          <template #default="{ row }">{{ row.display_title || row.title || "未命名活动" }}</template>
        </el-table-column>
        <el-table-column prop="class_name" label="所属班级" min-width="130">
          <template #default="{ row }">{{ row.class_name || "—" }}</template>
        </el-table-column>
        <el-table-column label="所属分中心" min-width="150"><template #default="{ row }">{{ activityCenter(row, organizations).name }}</template></el-table-column>
        <el-table-column label="活动类型" min-width="150">
          <template #default="{ row }">
            {{ activityTypeLabel(row.activity_type) }}
          </template>
        </el-table-column>
        <el-table-column label="扫码场次" width="100"><template #default="{ row }">{{ row.session_count }} 场次</template></el-table-column>
        <el-table-column label="报名人数" width="110" align="right"><template #default="{ row }">{{ registrationCount(row) ?? "待核实" }}</template></el-table-column>
        <el-table-column label="签到人数" width="120" align="right"><template #default="{ row }">{{ row.present_count ?? "待核实" }}</template></el-table-column>
        <el-table-column label="整体参会率" width="130" align="right"><template #default="{ row }">{{ overallRate(row) }}</template></el-table-column>
        <el-table-column label="操作" width="190" fixed="right">
          <template #default="{ row }">
            <el-button type="primary" link @click="openActivityDetail(row)">
              查看明细
            </el-button>
            <el-button v-if="canDeleteActivity" type="danger" link
              :loading="deletingGroupId === row.id"
              :disabled="deletingGroupId !== null && deletingGroupId !== row.id"
              @click="deleteActivity(row)">
              删除
            </el-button>
          </template>
        </el-table-column>
      </el-table>
    </el-card>

    <el-dialog
      v-model="detailVisible"
      :title="detail ? `活动明细 · ${detailDisplayTitle || detail.group.title || '未命名活动'}` : '活动明细'"
      width="1120px"
      top="5vh"
      class="activity-detail-dialog"
    >
      <div v-loading="detailLoading">
        <template v-if="detail">
          <div class="detail-overview">
            <div>
              <span>活动日期</span>
              <strong>{{ detail.group.event_date }}</strong>
            </div>
            <div>
              <span>所属班级</span>
              <strong>{{ detail.group.class_name || "—" }}</strong>
            </div>
            <div>
              <span>所属分中心</span>
              <strong>{{ activityCenter(detail.group, organizations).name }}</strong>
            </div>
            <div>
              <span>活动类型</span>
              <strong>{{ activityTypeLabel(detail.group.activity_type) }}</strong>
            </div>
            <div>
              <span>参会口径</span>
              <strong>{{ participationScopeLabel(detail.group) }}</strong>
            </div>
            <div>
              <span>{{ isClassMeeting(detail.group.activity_type) ? "报名人数（本班）" : "报名人次" }}</span>
              <strong>{{ registrationCount(detailSummary) ?? "待核实" }}</strong>
            </div>
            <div><span>{{ isClassMeeting(detail.group.activity_type) ? "整体签到人数（本班及本班师资去重）" : "已签到人次" }}</span><strong>{{ detailSummary.present_count ?? "待核实" }}</strong></div>
            <div v-if="isClassMeeting(detail.group.activity_type)"><span>整体参会率（含本班师资）</span><strong>{{ overallRate(detail.group) }}</strong></div>
            <div><span>扫码场次</span><strong>{{ visibleDetailSessions.length }}</strong></div>
          </div>

          <el-alert v-if="detail.group.overall_unresolved_record_count" type="warning" :closable="false"
            :title="`上午／下午已确认 ${detail.group.overall_identified_count} 人，另有 ${detail.group.overall_unresolved_record_count} 条签到缺少唯一身份，整体人数和参会率待核实。`" />

          <section v-if="detailClassBreakdown.length" class="detail-section">
            <div class="detail-section__heading">
              <h3>班级参会率明细</h3>
              <span>报告会按分中心汇总；此处可继续查看分中心内各班级的在册学员参会情况</span>
            </div>
            <el-table :data="detailClassBreakdown" size="small" stripe class="activity-table">
              <el-table-column prop="class_name" label="班级" min-width="220" />
              <el-table-column label="应参会人数" width="120" align="right">
                <template #default="{ row }">{{ row.class_member_count }}</template>
              </el-table-column>
              <el-table-column label="已签到学员" width="120" align="right">
                <template #default="{ row }">{{ row.class_present_count }}</template>
              </el-table-column>
              <el-table-column label="班级参会率" width="130" align="right">
                <template #default="{ row }">
                  {{ participationRate(row.class_present_count, row.class_member_count) }}
                </template>
              </el-table-column>
            </el-table>
          </section>

          <section class="detail-section">
            <el-alert v-if="isClassMeeting(detail.group.activity_type) && detail.group.overall_data_message" :title="detail.group.overall_data_message + ' 在册学长到场 ' + (detail.group.overall_member_present_count ?? '—') + ' 人，额外师资 ' + (detail.group.overall_staff_present_count ?? '—') + ' 人。'" type="info" :closable="false" style="margin-bottom:16px" />
            <div v-if="isClassMeeting(detail.group.activity_type)" class="konpa-overview">
              <strong>空巴签到 {{ konpaCount == null ? "待同步" : konpaCount + " 人" }}</strong>
              <span v-if="konpaIntent !== null">下午预计参加 {{ konpaIntent }} 人</span>
              <span>下午意向仅供统计，空巴现场扫码计 4 分，不计入班会整体参会率。</span>
              <el-button v-if="konpaSession" size="small" @click="detailSessionId = konpaSession.id">查看空巴明细</el-button>
              <span v-else>空巴场次明细待同步</span>
            </div>
            <el-radio-group v-model="detailSessionId" class="session-switch" aria-label="查看扫码场次">
              <el-radio-button :value="0">全部场次</el-radio-button>
              <el-radio-button v-for="session in detail.sessions" :key="session.id" :value="session.id">
                {{ activitySessionLabel(detail.group.activity_type, session.session_code) }}
              </el-radio-button>
            </el-radio-group>
            <div class="detail-section__heading">
              <h3>场次汇总</h3>
              <span>班级会顶部整体统计不随场次切换：上午、下午签到合并去重，计入本班在册学员及正式为本班服务的班主任、副班主任、辅导员；分母仍为本班在册人数。班级精进组、观摩组不计入应参人数和参与率，自愿签到计入现场人数；空巴、其他跨班人员和嘉宾不计入整体参会率；各场报名、签到和积分保留在下方明细中。其他活动按原参会口径统计。</span>
            </div>
            <el-table :data="visibleDetailSessions" size="small" stripe class="activity-table">
              <el-table-column prop="session_name" label="场次" min-width="180">
                <template #default="{ row }">{{ activitySessionLabel(row.activity_type || detail?.group.activity_type, row.session_code) }}</template>
              </el-table-column>
              <el-table-column label="计划时间" width="150">
                <template #default="{ row }">{{ formatDateTime(row.scheduled_start_at) }}</template>
              </el-table-column>
              <el-table-column label="报名人数" width="100" align="right">
                <template #default="{ row }">{{ registrationCount(row) ?? "待核实" }}</template>
              </el-table-column>
              <el-table-column label="应参会人数" width="110" align="right">
                <template #default="{ row }">{{ detailParticipationRoster(row) || "—" }}</template>
              </el-table-column>
              <el-table-column label="现场已签到" width="100" align="right">
                <template #default="{ row }">{{ row.present_count }}</template>
              </el-table-column>
              <el-table-column label="签到率" width="100" align="right">
                <template #default="{ row }">{{ recordAttendanceRate(row.present_count, registrationCount(row)) }}</template>
              </el-table-column>
              <el-table-column label="参会率" width="100" align="right">
                <template #default="{ row }">{{ participationRate(detailParticipationPresent(row), detailParticipationRoster(row)) }}</template>
              </el-table-column>
              <el-table-column label="积分" width="90" align="right">
                <template #default="{ row }">{{ row.total_points ?? "—" }}</template>
              </el-table-column>
            </el-table>
          </section>

          <section class="detail-section">
            <div class="detail-section__heading">
              <h3>签到明细</h3>
              <div class="detail-section__actions">
                <span>{{ confirmationLabel }}</span>
                <el-button v-if="hasPerms('attendance:adjudicate') && detail.group.activity_type === 'CLASS_MEETING' && (!detail.confirmation?.confirmed || detail.confirmation?.settlement_status === 'PENDING_ENABLEMENT')"
                  type="primary" size="small" :loading="savingAttendance" @click="finalizeAttendance">
                  最终确认全部场次签到
                </el-button>
                <el-button
                  type="primary"
                  plain
                  size="small"
                  :loading="downloadingRecords"
                  @click="downloadDetailRecords"
                >
                  下载签到明细 Excel
                </el-button>
              </div>
            </div>
            <el-table :data="visibleDetailRecords" size="small" stripe max-height="380">
              <el-table-column prop="name_snapshot" label="姓名" min-width="120" />
              <el-table-column prop="member_code_snapshot" label="学员编号" min-width="150" />
              <el-table-column label="场次" min-width="140">
                <template #default="{ row }">{{ activitySessionLabel(row.activity_type || detail?.group.activity_type, row.session_code) }}</template>
              </el-table-column>
              <el-table-column label="参与类型" width="100">
                <template #default="{ row }">{{ participantTypeLabel(row.participant_type) }}</template>
              </el-table-column>
              <el-table-column label="状态" width="110">
                <template #default="{ row }">
                  <el-tag :type="row.attendance_status === 'PRESENT' || row.attendance_status === 'MANUAL_PRESENT' ? 'success' : 'info'" size="small">
                    {{ attendanceStatusLabel(row.attendance_status) }}
                  </el-tag>
                </template>
              </el-table-column>
              <el-table-column label="签到时间" width="150">
                <template #default="{ row }">{{ checkedAtLabel(row) }}</template>
              </el-table-column>
              <el-table-column label="迟到" width="80">
                <template #default="{ row }">{{ attendanceFlagLabel(row.is_late, row.final_points) }}</template>
              </el-table-column>
              <el-table-column label="早退" width="80">
                <template #default="{ row }">{{ attendanceFlagLabel(row.is_early_leave, row.final_points) }}</template>
              </el-table-column>
              <el-table-column label="积分" width="80">
                <template #default="{ row }">{{ attendancePointsLabel(row.final_points) }}</template>
              </el-table-column>
              <el-table-column v-if="hasPerms('attendance:adjudicate')" label="操作" width="90" fixed="right">
                <template #default="{ row }">
                  <el-button v-if="canMakeup(row as AttendanceRecord)" link type="primary" @click="openMakeup(row as AttendanceRecord)">补签</el-button>
                </template>
              </el-table-column>
            </el-table>
          </section>
        </template>
      </div>
    </el-dialog>
    <el-dialog v-model="makeupVisible" title="补录活动签到" width="480px" append-to-body>
      <p>{{ makeupRecord?.name_snapshot }} · {{ makeupRecord?.session_name || makeupRecord?.session_code }}</p>
      <el-form label-position="top">
        <el-form-item label="实际到场时间（用于判断迟到）" required>
          <el-date-picker v-model="makeupTime" type="datetime" value-format="YYYY-MM-DD HH:mm:ss" placeholder="选择活动当天实际到场时间" />
        </el-form-item>
        <el-form-item label="补签原因 / 核实依据" required>
          <el-input v-model="makeupReason" type="textarea" maxlength="500" show-word-limit />
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="makeupVisible = false">取消</el-button>
        <el-button type="primary" :loading="savingAttendance" @click="saveMakeup">保存补签</el-button>
      </template>
    </el-dialog>
  </div>
</template>

<style scoped>
.activity-page {
  display: grid;
  gap: 18px;
  padding: 20px;
}
.page-head {
  display: flex;
  align-items: end;
  justify-content: space-between;
  padding: 28px;
  color: #f8fbff;
  background: linear-gradient(125deg, #18364e, #2c6680);
  border-radius: 18px;
}
.page-head p {
  margin: 0 0 8px;
  color: #a8d9eb;
  letter-spacing: 0.18em;
}
.page-head h1 {
  margin: 0 0 10px;
  font-size: 28px;
}
.page-head span {
  color: #d4eaf2;
}
.head-filters {
  display: flex;
  align-items: center;
  gap: 10px;
}
.activity-filters { display: flex; flex-wrap: wrap; gap: 12px; align-items: center; }
.activity-filters .el-select { width: 180px; }
.activity-filters :deep(.el-date-editor) { max-width: 340px; }
.konpa-overview { display: flex; align-items: center; flex-wrap: wrap; gap: 8px 16px; padding: 12px 16px; margin-bottom: 16px; background: var(--el-color-primary-light-9); border-radius: 8px; font-size: 14px; }
.konpa-overview strong { color: var(--el-color-primary); }
.session-switch { margin-bottom: 18px; }
.summary {
  display: grid;
  grid-template-columns: repeat(4, minmax(0, 1fr));
  gap: 14px;
}
.summary :deep(.el-statistic) {
  padding: 18px;
  background: var(--el-bg-color);
  border: 1px solid var(--el-border-color-light);
  border-radius: 14px;
}
.rate-definition {
  margin-bottom: 12px;
  padding: 10px 14px;
  color: var(--el-text-color-secondary);
  font-size: 13px;
  line-height: 1.6;
  background: var(--el-fill-color-lighter);
  border-radius: 8px;
}
.activity-table {
  width: 100%;
}
.activity-table :deep(.el-table__header th) {
  color: var(--el-text-color-primary);
  font-weight: 600;
  background: var(--el-fill-color-light);
}
.activity-table :deep(.el-table__cell) {
  padding: 12px 0;
}
.activity-table :deep(.cell) {
  line-height: 1.45;
  white-space: normal;
  word-break: break-word;
}
.activity-table :deep(.el-table__body tr:hover > td) {
  background: var(--el-color-primary-light-9);
}
.rate-low {
  color: var(--el-color-danger);
  font-weight: 600;
}
.detail-overview {
  display: grid;
  grid-template-columns: repeat(4, minmax(0, 1fr));
  gap: 12px;
  margin-bottom: 22px;
}
.detail-overview > div {
  display: grid;
  gap: 7px;
  padding: 14px 16px;
  border: 1px solid var(--el-border-color-light);
  border-radius: 10px;
  background: var(--el-fill-color-lighter);
}
.detail-overview span,
.detail-section__heading span {
  color: var(--el-text-color-secondary);
  font-size: 12px;
}
.detail-overview strong {
  color: var(--el-text-color-primary);
  font-size: 18px;
}
.detail-overview .detail-rate {
  color: var(--el-color-primary);
}
.detail-section + .detail-section {
  margin-top: 24px;
}
.detail-section__heading {
  display: flex;
  align-items: baseline;
  gap: 12px;
  margin-bottom: 10px;
}
.detail-section__actions {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex: 1;
  gap: 12px;
}
.detail-section__heading h3 {
  margin: 0;
  color: var(--el-text-color-primary);
  font-size: 16px;
}
@media (max-width: 900px) {
  .page-head,
  .head-filters {
    align-items: stretch;
    flex-direction: column;
  }
  .summary {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }
  .detail-overview {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }
}
@media (max-width: 600px) {
  .detail-overview {
    grid-template-columns: 1fr;
  }
  .detail-section__actions {
    align-items: flex-start;
    flex-direction: column;
  }
}
</style>
