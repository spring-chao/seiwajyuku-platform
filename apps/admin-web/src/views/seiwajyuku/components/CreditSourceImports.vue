<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, reactive, ref, watch } from "vue";
import { ElMessage, ElMessageBox } from "element-plus";
import { useUserStoreHook } from "@/store/modules/user";
import { getMembers, type Member } from "@/api/seiwajyuku";
import { creditSettlementErrorMessage } from "@/utils/creditSettlementError";
import {
  sourceWorkbench,
  sourceGet,
  sourceExportOptions,
  sourceTemplate,
  sourceExport,
  readingMonthlyRoster,
  readingMonthlyExport,
  readingWeeklyRoster,
  readingWeeklyExport,
  readingWeeklySyncStatus,
  requestReadingWeeklySync,
  annualClassCreditExport,
  classMeetingEvaluationExport,
  monthlyCoreOptions,
  monthlyCoreExport,
  monthlyCoreStatus,
  monthlyCorePrepare,
  type MonthlyCoreStatus,
  type ReadingWeeklyMember,
  type ReadingWeeklyPause,
  type ReadingSyncStatus,
  sourcePreview,
  sourceRegister,
  sourceFindSaved,
  sourceCreateBatches,
  sourceSubmitPostingJob,
  sourcePausePostingJob,
  sourceSetupPostingJobs,
  sourceReconcile,
  sourceSetup,
  sourcePrepareCalendar,
  type SourceKind,
  type SourceWorkbench,
  type SourcePreview,
  type SourceImport,
  type SourceForm
} from "@/api/credit-source-imports";
const emit = defineEmits<{ posted: [] }>();
const permissions = computed(() => useUserStoreHook().permissions || []);
const canManage = computed(() =>
  [
    "members:read",
    "plans:credit_settlement_manage",
    "plans:credit_settlement_preview"
  ].every(p => permissions.value.includes(p))
);
const canExport = computed(() =>
  ["exports:normal", "members:read", "plans:credit_settlement_preview"].every(
    p => permissions.value.includes(p)
  )
);
const state = ref<SourceWorkbench>();
const preview = ref<SourcePreview>();
const detail = ref<SourceImport>();
const file = ref<File>();
const busy = ref(false);
const posting = ref(false);
const jobActive = (r?: SourceImport) => !!r?.posting_job && ["PENDING", "RUNNING"].includes(r.posting_job.status);
const jobLabels = { PENDING: "已提交，等待后台处理", RUNNING: "后台正在入账", PAUSED: "任务已暂停", SUCCEEDED: "后台任务已完成", NEEDS_REVIEW: "任务已停止，请核对后继续" };
let progressTimer: ReturnType<typeof setInterval> | undefined;
let polling = false;
onBeforeUnmount(() => { if (progressTimer) clearInterval(progressTimer); });
watch(() => [detail.value?.id, detail.value?.posting_job?.status], () => {
  if (progressTimer) clearInterval(progressTimer);
  if (!jobActive(detail.value)) return;
  progressTimer = setInterval(async () => {
    const id = detail.value?.id;
    if (!id || polling) return;
    polling = true;
    try {
      const receipt = (await sourceGet(id)).data;
      if (detail.value?.id === id) updateReceipt(receipt);
    } catch { /* Read-only polling never retries a posting mutation. Manual refresh remains available. */ }
    finally { polling = false; }
  }, 10000);
});
const canReconcile = computed(() => permissions.value.includes("plans:credit_settlement_reconcile"));
const error = ref("");
const exportClasses = ref<{ id: string; name: string; center_name?: string }[]>([]);
const form = reactive({
  kind: "CLASS_MEETING" as SourceKind,
  class_id: "",
  cycle_id: undefined as number | undefined,
  actual_start: "",
  source_note: ""
});
const exportForm = reactive({ class_id: "", from: "2026-10-01", to: "", member_id: undefined as number | undefined });
const weeklyForm = reactive({ class_id: "", occurred_from: "", occurred_to: "" });
const exportCenters = ref<{ id: string; name: string }[]>([]);
const reportToday = new Intl.DateTimeFormat("sv-SE", {timeZone:"Asia/Shanghai",year:"numeric",month:"2-digit",day:"2-digit"}).format(new Date());
const readingMode = ref<"week" | "month">("week");
const readingMonth = ref(new Date(Date.parse(reportToday + "T00:00:00Z") - 86400000).toISOString().slice(0, 7));
const annualYear = ref<number>();
const annualCutoff = ref("");
const evaluationForm = reactive({ class_id: "", month: reportToday.slice(0, 7) });
const recentStart = () => new Date(Date.parse(reportToday + "T00:00:00Z") - 6 * 86400000).toISOString().slice(0, 10);
const importFilters = reactive({ class_id: "", kind: "", status: "", created_from: recentStart(), created_to: reportToday });
const appliedImportFilters = ref({ ...importFilters });
const importPage = ref(1);
const importLoading = ref(false);
let importRequest = 0;
const importStatusOptions = { SAVED: "来源已保存", READY: "待确认入账", PENDING: "等待后台处理", RUNNING: "后台入账中", PAUSED: "已暂停", NEEDS_REVIEW: "待核对", SUCCEEDED: "后台任务完成", COMPLETE: "已入账", POSTING: "入账中", PARTIAL_FAILED: "部分失败", NO_CREDIT: "无新增学分" };
const loadImports = async () => {
  const version = ++importRequest;
  importLoading.value = true;
  try {
    const response = await sourceWorkbench({ ...appliedImportFilters.value, page: importPage.value, page_size: 20 });
    if (version === importRequest) state.value = response.data;
  } finally { if (version === importRequest) importLoading.value = false; }
};
const queryImports = () => perform(async () => {
  if (importFilters.created_from && importFilters.created_to && importFilters.created_from > importFilters.created_to) throw new Error("开始日期不能晚于结束日期");
  appliedImportFilters.value = { ...importFilters }; importPage.value = 1;
  await loadImports();
}, true);
const resetImports = () => {
  Object.assign(importFilters, { class_id: "", kind: "", status: "", created_from: recentStart(), created_to: reportToday });
  return queryImports();
};
const turnImportPage = (page: number) => perform(async () => { importPage.value = page; await loadImports(); }, true);
const monthlyForm = reactive({ center_id: "", month: new Date(Date.UTC(Number(reportToday.slice(0,4)),Number(reportToday.slice(5,7))-1,0)).toISOString().slice(0,7) });
const monthlyState = ref<MonthlyCoreStatus>();
const monthlyNotice = ref("");
let monthlyTimer: ReturnType<typeof setInterval> | undefined;
let monthlyGeneration = 0;
let monthlyReading = false;
let monthlyDisposed = false;
const monthlyStatusText = computed(() => monthlyNotice.value || ({MISSING:"尚未生成，点击后在后台生成",PENDING:"已进入后台生成队列，可离开页面稍后下载",RUNNING:"后台正在生成，可离开页面稍后下载",READY:"文件已生成，可直接下载",FAILED:"生成未完成，点击可重新生成",EXPIRED:"任务已超时，点击可重新生成"}[monthlyState.value?.status || "MISSING"]));
const refreshMonthlyStatus = async () => {
  if (!monthlyForm.center_id || !monthlyForm.month || monthlyReading) return;
  const generation = monthlyGeneration;
  const {center_id,month} = monthlyForm;
  monthlyReading = true;
  try {
    const result = (await monthlyCoreStatus(center_id,month)).data;
    if (generation !== monthlyGeneration) return;
    monthlyState.value = result; monthlyNotice.value = "";
    if (["PENDING","RUNNING"].includes(result.status)) {if (!monthlyTimer) watchMonthlyProgress();}
    else if (monthlyTimer) {clearInterval(monthlyTimer);monthlyTimer=undefined;}
  } catch {if (generation === monthlyGeneration) monthlyNotice.value = "状态读取未完成，点击导出可重新查看";}
  finally {monthlyReading=false;if(!monthlyDisposed && generation!==monthlyGeneration)void refreshMonthlyStatus();}
};
const watchMonthlyProgress = () => {
  if (monthlyTimer) clearInterval(monthlyTimer);
  monthlyTimer=setInterval(refreshMonthlyStatus,5000);
};
watch(() => [monthlyForm.center_id,monthlyForm.month], () => {
  monthlyGeneration++; monthlyState.value=undefined;monthlyNotice.value="";
  if(monthlyTimer)clearInterval(monthlyTimer);monthlyTimer=undefined;
  void refreshMonthlyStatus();
});
onBeforeUnmount(() => {monthlyDisposed=true;monthlyGeneration++;if(monthlyTimer)clearInterval(monthlyTimer);});
const exportMonthlyCore = () => perform(async () => {
  if (!monthlyForm.center_id || !monthlyForm.month) throw new Error("请选择分中心和统计月份");
  const generation = monthlyGeneration;
  const {center_id,month} = monthlyForm;
  const center = exportCenters.value.find(c => c.id === center_id);
  const result=monthlyState.value?.status === 'READY' ? monthlyState.value : (await monthlyCorePrepare(center_id,month)).data;
  if(generation!==monthlyGeneration)return;
  monthlyState.value=result;monthlyNotice.value="";
  if(result.status === "READY") download(await monthlyCoreExport(center_id,month), `${center?.name || "分中心"}${month}核心数据.xlsx`);
  else {watchMonthlyProgress();ElMessage.success("已在后台生成，完成后点击导出即可下载");}
}, true);
const monthlyGenerating = computed(() => ["PENDING", "RUNNING"].includes(monthlyState.value?.status || ""));
const refreshMonthlyCore = () => perform(async () => {
  if (!monthlyForm.center_id || !monthlyForm.month) throw new Error("请选择分中心和统计月份");
  const generation = monthlyGeneration;
  const {center_id, month} = monthlyForm;
  const result = (await monthlyCorePrepare(center_id, month, true)).data;
  if (generation !== monthlyGeneration) return;
  monthlyState.value = result;
  monthlyNotice.value = "";
  watchMonthlyProgress();
  ElMessage.success("已提交后台刷新，生成完成后可导出最新数据");
}, true);
const weeklyMembers = ref<ReadingWeeklyMember[]>([]);
const weeklyPauses = ref<ReadingWeeklyPause[]>([]);
const syncReceipt = ref<ReadingSyncStatus>();
const syncNotice = ref("");
const canSyncReading = computed(() => canManage.value && [
  "plans:credit_activity_fact_manage", "plans:credit_settlement_post"
].every(permission => permissions.value.includes(permission)));
const syncActive = computed(() => ["QUEUED", "RUNNING"].includes(syncReceipt.value?.status || ""));
const syncLabels = {
  MISSING: "该日期范围暂无同步回执",
  QUEUED: "已排队，后台将在下一轮处理",
  RUNNING: "正在从学习平台官网同步",
  SUCCESS: "已完成同步，可导出最新数据",
  PARTIAL_PENDING_IDENTITY: "已保存可匹配的记录，部分来源仍待核对",
  POSTING_PENDING: "来源已保存，学分正在入账",
  SOURCE_SAVED_POSTING_NOT_CREATED: "来源已保存，学分待入账",
  NEEDS_REVIEW: "同步或入账仍需核对，请查看学分来源记录",
  FAILED: "同步未完成，可重新同步"
};
let syncVersion = 0;
let syncTimer: ReturnType<typeof setTimeout> | undefined;
const stopSyncPolling = () => {
  if (syncTimer) clearTimeout(syncTimer);
  syncTimer = undefined;
};
const readSyncStatus = async (version: number) => {
  if (!canSyncReading.value || version !== syncVersion) return;
  try {
    checkWeeklySelection();
  } catch {
    return;
  }
  const wasActive = syncActive.value;
  try {
    const { data } = await readingWeeklySyncStatus({ ...weeklyForm });
    if (version !== syncVersion) return;
    syncReceipt.value = data;
    syncNotice.value = "";
  } catch {
    if (version !== syncVersion) return;
    syncNotice.value = "同步状态暂不可用";
  }
  if (syncActive.value || (wasActive && syncNotice.value))
    syncTimer = setTimeout(() => void readSyncStatus(version), 12000);
};
onBeforeUnmount(() => { syncVersion++; stopSyncPolling(); });
watch(() => [weeklyForm.class_id, weeklyForm.occurred_from, weeklyForm.occurred_to, readingMode.value, readingMonth.value], () => {
  weeklyMembers.value = [];
  weeklyPauses.value = [];
  syncVersion++;
  stopSyncPolling();
  syncReceipt.value = undefined;
  syncNotice.value = "";
  if (readingMode.value === "week") void readSyncStatus(syncVersion);
});
const checkWeeklySelection = () => {
  if (!weeklyForm.class_id || !weeklyForm.occurred_from || !weeklyForm.occurred_to)
    throw new Error("请选择班级和完整的每周统计日期；跨月周分段导出");
  const first = new Date(weeklyForm.occurred_from + "T00:00:00");
  const last = new Date(weeklyForm.occurred_to + "T00:00:00");
  const monday = (d: Date) => { const x = new Date(d); x.setDate(x.getDate() - (x.getDay() + 6) % 7); return x.getTime(); };
  if (last < first || monday(first) !== monday(last))
    throw new Error("每次请选择同一自然周内最多7天的日期");
  if (weeklyForm.occurred_from.slice(0,7) !== weeklyForm.occurred_to.slice(0,7))
    throw new Error("跨月的一周请按自然月分段导出");
};
const monthlySelection = () => {
  if (!weeklyForm.class_id || !readingMonth.value) throw new Error("请选择班级和统计月份");
  return { class_id: weeklyForm.class_id, month: readingMonth.value };
};
const exportMonthlyReading = () => perform(async () => {
  const selection = monthlySelection();
  if (weeklyPauses.value.some(p => !p.member_id || !p.occurred_from || !p.occurred_to))
    throw new Error("请补全暂停学员和暂停日期");
  const pauses = weeklyPauses.value.map(p => ({ ...p }));
  download(await readingMonthlyExport({ ...selection, pauses }), `班级每月读书打卡统计_${selection.month}.xlsx`);
}, true);
const loadWeeklyRoster = () => perform(async () => {
  if (readingMode.value === "month") {
    const { class_id, month } = monthlySelection();
    const { data } = await readingMonthlyRoster(class_id, month);
    if (readingMode.value !== "month" || class_id !== weeklyForm.class_id || month !== readingMonth.value) return;
    if (!data.members.length) throw new Error("所选月份没有有效班级名册");
    weeklyMembers.value = data.members;
    weeklyPauses.value.push({ member_id: undefined, occurred_from: data.occurred_from, occurred_to: data.occurred_to, reason: "TEMPORARY" });
    return;
  }
  checkWeeklySelection();
  const version = syncVersion;
  const { data } = await readingWeeklyRoster(weeklyForm.class_id, weeklyForm.occurred_from, weeklyForm.occurred_to);
  if (version !== syncVersion) return;
  weeklyMembers.value = data.members;
  if (!weeklyMembers.value.length) throw new Error("所选区间没有有效班级名册");
  weeklyPauses.value.push({ member_id: undefined, occurred_from: weeklyForm.occurred_from, occurred_to: weeklyForm.occurred_to, reason: "TEMPORARY" });
});
const syncWeeklyReading = () => perform(async () => {
  checkWeeklySelection();
  const version = ++syncVersion;
  stopSyncPolling();
  const { data } = await requestReadingWeeklySync({ ...weeklyForm });
  if (version !== syncVersion) return;
  syncReceipt.value = data;
  syncNotice.value = "";
  void readSyncStatus(version);
}, true);
const exportWeeklyReading = () => perform(async () => {
  checkWeeklySelection();
  if (weeklyPauses.value.some(p => !p.member_id || !p.occurred_from || !p.occurred_to))
    throw new Error("请补全临时暂停学员和日期，或移除空行");
  const request = { ...weeklyForm, pauses: weeklyPauses.value.map(p => ({...p})) };
  download(await readingWeeklyExport(request), `班级每周读书打卡统计_${request.occurred_from}_${request.occurred_to}.xlsx`);
}, true);
const exportMembers = ref<Member[]>([]);
const searchingMembers = ref(false);
let memberSearch = 0;
async function searchExportMembers(keyword: string) {
  const generation = ++memberSearch;
  searchingMembers.value = true;
  try {
    const response = await getMembers({ keyword: keyword.trim() || undefined,
      class_org_unit_id: exportForm.class_id || undefined, status: "ALL", page_size: 20 });
    if (generation === memberSearch) exportMembers.value = response.data.items;
  } catch { if (generation === memberSearch) ElMessage.error("学员检索失败，请重试"); }
  finally { if (generation === memberSearch) searchingMembers.value = false; }
}
watch(() => exportForm.class_id, () => {
  memberSearch++;
  exportForm.member_id = undefined;
  exportMembers.value = [];
});
const slotLabel = (value: string) =>
  (
    ({ MORNING: "上午", AFTERNOON: "下午", KONPA: "空巴" }) as Record<
      string,
      string
    >
  )[value] || value;
const batchSummary = (value: unknown) => {
  const r = resolveRow(value);
  if (r?.posting_job) return jobLabels[r.posting_job.status];
  if (r?.source_only) return "原表已保存，未完成录音，无需入账";
  if (!r?.batches.length) return "来源已保存，待生成结算";
  const states = [...new Set(r.batches.filter(b => b.proposed_entry_count > 0).map(b => statuses[b.status] || b.status))];
  return (states.join("、") || "无新增学分") +
    (r.settlement_summary ? ` · 预计${r.settlement_summary.proposed_points}分 / 已入账${r.settlement_summary.posted_points}分` : "");
};
const choose = (event: Event) => {
  file.value = (event.target as HTMLInputElement).files?.[0];
};
const prepareCalendar = () =>
  perform(async () => {
    await sourcePrepareCalendar();
    await reload();
    ElMessage.success("读书工作日日历已准备，现有发布版本保留");
  });
const sourceDetails = (value: unknown) => {
  if (!value || typeof value !== "object") return "";
  const row = value as { record_json?: string; raw?: Record<string, unknown> };
  let record = row.raw;
  if (!record && row.record_json) {
    try {
      record = JSON.parse(row.record_json);
    } catch {
      return "来源内容待核对";
    }
  }
  if (!record || typeof record !== "object") return "";
  if (record.state) return String(record.state);
  return [
    "上午状态",
    "下午状态",
    "空巴状态",
    "已完成录音",
    "分享编号",
    "分享标题",
    "已评定优秀"
  ]
    .filter(k => record[k] != null)
    .map(k => `${k}：${record[k]}`)
    .join("；");
};
const labels: Record<string, string> = {
  CLASS_MEETING: "班会线下签到",
  DAILY_READING: "读书打卡",
  EXCELLENT_SHARE: "优秀分享"
};
const statuses: Record<string, string> = {
  DRY_RUN: "待确认入账",
  PENDING_APPROVAL: "待确认入账",
  APPROVED: "待入账",
  POSTING: "入账中",
  POSTED: "已入账",
  PARTIAL_FAILED: "部分失败，请核对",
  CLOSED: "已封账",
  CANCELLED: "已取消"
};
const rowStatuses: Record<string, string> = {
  READY: "可计分",
  NO_CREDIT: "不计分",
  DUPLICATE: "已有学分，跳过",
  SKIPPED_DUPLICATE: "已有学分，跳过",
  BLOCKED: "需修正"
};
const reasonLabels: Record<string, string> = {
  NOT_BUSINESS_DAY: "非工作日",
  NOT_BUSINESS_WORKDAY: "非工作日",
  FACT_NOT_CREDITABLE: "未完成录音或未确认完成",
  RECORDING_NOT_CONFIRMED: "未完成录音",
  PARTICIPATION_NOT_CONFIRMED: "未确认完成",
  MONTHLY_CAP_REACHED: "已达当月上限",
  DAILY_ALREADY_POSTED: "当天已入账",
  ALREADY_POSTED: "已入账",
  ZERO_POINTS: "本次无学分",
  FACT_CANCELLED: "未确认完成"
};
const cycles = computed(
  () =>
    state.value?.cycles.filter(c => c.class_org_unit_id === form.class_id) || []
);
const canImport = computed(() =>
  form.kind === "CLASS_MEETING"
    ? state.value?.can_import_attendance
    : state.value?.can_import_activity
);
let generation = 0;
watch(
  [
    file,
    () => form.kind,
    () => form.class_id,
    () => form.cycle_id,
    () => form.actual_start
  ],
  () => {
    generation++;
    preview.value = undefined;
  }
);
watch(
  () => form.class_id,
  () => {
    form.cycle_id = undefined;
    form.actual_start = "";
  }
);
const perform = async (action: () => Promise<void>, readOnly = false) => {
  if (busy.value) return;
  busy.value = true;
  error.value = "";
  try {
    await action();
  } catch (err) {
    const failure = err as {response?: {status?: number; data?: unknown}};
    let reported = err;
    if (typeof Blob !== "undefined" && failure?.response?.data instanceof Blob && failure.response.data.size <= 65536) {
      try { reported = {response: {...failure.response, data: JSON.parse(await failure.response.data.text())}}; } catch { /* retain safe generic message */ }
    }
    error.value = creditSettlementErrorMessage(
      reported,
      readOnly ? "导出未完成" : "操作未完成，请刷新查看实际结果；保存来源可用同一检查结果重试，不会重复保存",
      readOnly
    );
    ElMessage.error(error.value);
  } finally {
    busy.value = false;
  }
};
const reload = async () => {
  const tasks: { label: string; run: () => Promise<void> }[] = [];
  if (canManage.value)
    tasks.push({
      label: "来源记录读取失败",
      run: async () => {
        await loadImports();
      }
    });
  if (canExport.value)
    tasks.push({
      label: "导出班级读取失败",
      run: async () => {
        exportClasses.value = (await sourceExportOptions()).data.classes;
      }
    });
  if (canExport.value)
    tasks.push({
      label: "导出分中心读取失败",
      run: async () => { exportCenters.value = (await monthlyCoreOptions()).data.centers; }
    });
  const results = await Promise.allSettled(tasks.map(task => task.run()));
  const failures = results.flatMap((result, index) =>
    result.status === "rejected"
      ? [creditSettlementErrorMessage(result.reason, tasks[index].label)]
      : []
  );
  if (failures.length) error.value = failures.join("；");
};
const exportAnnual = () => perform(async () => {
  const selected = exportClasses.value.find(item => item.id === exportForm.class_id);
  if (!selected) throw new Error("请先选择一个班级");
  const month = annualCutoff.value || reportToday.slice(0, 7);
  const label = annualYear.value ? "第" + annualYear.value + "学年" : "学年";
  download(await annualClassCreditExport(selected.id, month, annualYear.value),
    selected.name + " " + label + "累计学分截至" + month + ".xlsx");
}, true);

const exportEvaluation = () => perform(async () => {
  const { class_id, month } = evaluationForm;
  const selected = exportClasses.value.find(item => item.id === class_id);
  if (!selected || !month) throw new Error("请选择统计月份和班级");
  download(await classMeetingEvaluationExport(class_id, month), `${selected.name} ${month} 班会评选.xlsx`);
}, true);

const download = (blob: Blob, filename: string) => {
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = filename;
  document.body.appendChild(a);
  a.click();
  a.remove();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
};
const getTemplate = () =>
  perform(async () => {
    if (!form.class_id) throw new Error("请先选择班级");
    download(
      await sourceTemplate(form.kind, form.class_id),
      labels[form.kind] + "模板.xlsx"
    );
  });
const uploadForm = (): SourceForm => {
  if (!form.class_id) throw new Error("请先选择班级");
  if (form.kind === "CLASS_MEETING" && (!form.cycle_id || !form.actual_start))
    throw new Error("请选择本次学习日并填写实际班会开始时间");
  return {
    kind: form.kind,
    class_id: form.class_id,
    source_note: form.source_note,
    options_json:
      form.kind === "CLASS_MEETING"
        ? JSON.stringify({
            cycle_id: form.cycle_id,
            actual_start: form.actual_start.replace(" ", "T") + "+08:00"
          })
        : "{}"
  };
};
const check = () =>
  perform(async () => {
    if (!file.value) throw new Error("请先选择填写后的.xlsx表格");
    const current = generation;
    const result = await sourcePreview(file.value, uploadForm());
    if (current === generation) preview.value = result.data;
  });
const register = () =>
  perform(async () => {
    if (
      !file.value ||
      !preview.value?.fingerprint ||
      !state.value?.storage_available ||
      !canImport.value
    )
      return;
    const checkedFingerprint = preview.value.fingerprint;
    const checkedForm = uploadForm();
    let saved;
    let recovered = false;
    try {
      saved = await sourceRegister(file.value, checkedForm, checkedFingerprint);
    } catch (err) {
      const status = (err as { response?: { status?: number } })?.response?.status;
      if (status && status < 500) throw err;
      // A missing reply is not a failed transaction. Read the receipt first;
      // never auto-submit the workbook again or claim that points were posted.
      try {
        const found = (await sourceFindSaved(checkedFingerprint, checkedForm.class_id, checkedForm.kind)).data;
        if (found.id) {
          saved = { data: { id: found.id, idempotent: true } };
          recovered = true;
        }
      } catch { /* Keep the original error and checked fingerprint for a safe retry. */ }
      if (!saved) throw err;
    }
    preview.value = undefined;
    await reload();
    ElMessage.success(recovered ? "已核实来源保存成功；请生成结算并核对后确认入账" : saved?.data?.idempotent ? "这份来源已保存，已打开原记录；本次没有新增学分" : "来源已保存，请生成结算并核对每人分数后确认入账");
    if (saved?.data?.id) {
      try { detail.value = (await sourceGet(saved.data.id)).data; }
      catch (err) {
        error.value = creditSettlementErrorMessage(err, "来源已保存，但明细读取失败，请刷新来源记录");
        ElMessage.error(error.value);
      }
    }
  });
const resolveRow = (value: unknown) => {
  if (!value || typeof value !== "object" || !("id" in value)) return;
  if (detail.value?.id === value.id) return detail.value;
  return state.value?.imports.find(r => r.id === value.id);
};
const updateReceipt = (receipt: SourceImport) => {
  detail.value = receipt;
  const index = state.value?.imports.findIndex(r => r.id === receipt.id) ?? -1;
  if (state.value && index >= 0) state.value.imports[index] = receipt;
};
const refreshDetail = () => perform(async () => {
  if (detail.value) updateReceipt((await sourceGet(detail.value.id)).data);
  await reload();
});
const recover = () => perform(async () => {
  if (!detail.value || !canReconcile.value) return;
  await ElMessageBox.confirm("只核对中断状态，不新增学分。系统会检查已有账本；最近30分钟仍有处理进度时不会恢复。", "核对中断状态");
  updateReceipt((await sourceReconcile(detail.value.id)).data);
  await reload();
  ElMessage.success("中断状态已核对，请检查剩余分数后继续入账");
});
const show = (value: unknown) =>
  perform(async () => {
    const row = resolveRow(value);
    if (row) detail.value = (await sourceGet(row.id)).data;
  });
const eligible = (value: unknown) => {
  const r = resolveRow(value);
  const active = r?.batches.filter(b => b.proposed_entry_count > 0) || [];
  return !!r && permissions.value.includes("plans:credit_settlement_post") &&
    state.value?.posting_jobs_available !== false &&
    !jobActive(r) &&
    active.some(b => ["DRY_RUN", "PENDING_APPROVAL", "APPROVED", "PARTIAL_FAILED"].includes(b.status)) &&
    active.every(b => ["DRY_RUN", "PENDING_APPROVAL", "APPROVED", "POSTED", "PARTIAL_FAILED"].includes(b.status));
};
const periodLabel = (row: {period_start?: string; period_end?: string}) =>
  row.period_start === row.period_end ? row.period_start : `${row.period_start || ""} 至 ${row.period_end || ""}`;
const act = async (value: unknown, operation: "generate" | "confirm") => {
  const r = resolveRow(value);
  if (!r || busy.value) return;
  await perform(async () => {
    if (operation === "generate") {
      detail.value = (await sourceCreateBatches(r.id)).data;
      await reload();
      ElMessage.success("结算已生成，请核对每人分数后确认入账");
      return;
    }
    const current = (await sourceGet(r.id)).data;
    detail.value = current;
    const resume = current.batches.some(b => b.status === "PARTIAL_FAILED");
    try {
      await ElMessageBox.confirm(
        `${current.class_name} · ${labels[current.source_kind]} · ${periodLabel(current)}，共${current.member_count}人、${current.settlement_summary.entry_count}笔，预计${current.settlement_summary.proposed_points}分，已入账${current.settlement_summary.posted_points}分。确认将其余有效学分入账？已入账条目不会重复计分。`,
        resume ? "确认继续入账未完成条目" : "确认学分入账", { confirmButtonText: resume ? "继续入账" : "确认入账", cancelButtonText: "返回检查" }
      );
    } catch { return; }
    posting.value = true;
    try {
      const submitted = (await sourceSubmitPostingJob(r.id, current.settlement_fingerprint, resume)).data;
      updateReceipt({ ...current, posting_job: submitted.job });
    } catch (err) {
      try { updateReceipt((await sourceGet(r.id)).data); } catch { /* Preserve the last durable progress receipt. */ }
      await reload();
      if (!jobActive(detail.value) && !detail.value?.posting_progress?.completed) throw err;
    } finally {
      posting.value = false;
    }
    await reload();
    emit("posted");
    if (detail.value?.posting_job?.status === "NEEDS_REVIEW") ElMessage.warning("任务触发结果待核对，请刷新状态后再确认继续；已入账结果会保留");
    else ElMessage.success(detail.value?.posting_progress?.completed ? "本次入账已完成" : "后台任务已触发，可关闭页面；重新打开原记录可查看进度");
  });
};
const pausePostingJob = () => perform(async () => {
  if (!detail.value) return;
  const id = detail.value.id;
  const result = (await sourcePausePostingJob(id)).data;
  if (detail.value?.id === id) updateReceipt({ ...detail.value, posting_job: result.job });
  ElMessage.success("暂停请求已保存，后台会在当前小段完成后暂停");
});
const setupPostingJobs = () => perform(async () => {
  if (!state.value?.posting_jobs_setup_allowed) return;
  await ElMessageBox.confirm("将按当前发布版本新增后台任务表，保留已有来源、结算和学分。按需触发接入需由技术人员核验。", "准备后台任务存储");
  await sourceSetupPostingJobs(state.value);
  await reload();
  ElMessage.success("后台任务存储已准备，请核验按需触发后使用");
});
const setup = () =>
  perform(async () => {
    if (!state.value?.setup_allowed) return;
    const key = "credit-source-storage-0072";
    if (localStorage.getItem(key))
      throw new Error("准备已提交，请刷新核验实际结构，不重复执行");
    localStorage.setItem(
      key,
      JSON.stringify({
        commit: state.value.release_commit,
        at: new Date().toISOString()
      })
    );
    await sourceSetup(state.value);
    await reload();
  });
const exportFile = () =>
  perform(async () => {
    if (!exportForm.from) throw new Error("请选择统计开始日期");
    download(
      await sourceExport(exportForm.class_id, exportForm.from, exportForm.to, exportForm.member_id),
      "班级学分公示板.xlsx"
    );
  }, true);
const reasons = (values?: string[]) =>
  (values || []).map(v => reasonLabels[v] || v).join("；");
onMounted(() => perform(reload));
</script>
<template>
  <el-card v-if="canManage || canExport" shadow="never" class="source-card">
    <template #header
      ><div class="heading">
        <strong>表格计学分与导出</strong
        ><el-button :disabled="busy" @click="perform(reload)"
          >刷新来源记录</el-button
        >
      </div></template
    >
    <el-alert
      v-if="error"
      :title="error"
      type="error"
      :closable="false"
      show-icon
    />
    <el-alert v-if="canManage && state?.posting_jobs_available === false" title="后台入账任务尚未准备，请由管理员完成任务存储与按需触发接入后使用。" type="warning" :closable="false" show-icon />
    <el-button v-if="state?.posting_jobs_setup_allowed" :disabled="busy" @click="setupPostingJobs">准备后台入账任务存储</el-button>
    <section v-if="canExport" class="section">
      <strong>导出学分</strong>
      <p>
        每班一张公示板。总分按统计区间累计，七项明细显示截止月在区间内的学分。指定学员时只显示本人所在行，排名和人均仍按全班计算。
        班级人均学分＝参评学员总分之和 ÷ 参评人数。零分计入人数，停学学员、带班级前缀的精进组及观摩组不参评。
      </p>
      <el-form inline
        ><el-form-item label="班级"
          ><el-select
            v-model="exportForm.class_id"
            clearable
            placeholder="全部授权班级"
            filterable
            ><el-option
              v-for="c in exportClasses"
              :key="c.id"
              :label="c.center_name ? `${c.name} · ${c.center_name}` : c.name"
              :value="c.id" /></el-select></el-form-item
        ><el-form-item label="学员">
          <el-select v-model="exportForm.member_id" filterable remote clearable
            :remote-method="searchExportMembers" :loading="searchingMembers" placeholder="全部学员；输入姓名或编号搜索"
            style="width: 290px" @visible-change="value => value && searchExportMembers('')">
            <el-option v-for="member in exportMembers" :key="member.id" :value="member.id"
              :label="`${member.name} · ${member.member_code} · ${member.class_name || '未分班'}`" />
          </el-select>
        </el-form-item><el-form-item label="统计日期"
          ><el-date-picker
            v-model="exportForm.from"
            type="date"
            value-format="YYYY-MM-DD"
            placeholder="开始日期" /><span>至</span
          ><el-date-picker
            v-model="exportForm.to"
            type="date"
            value-format="YYYY-MM-DD"
            placeholder="今天" /></el-form-item
        ><el-button type="primary" :loading="busy" @click="exportFile"
          >导出学分（班级公示板）</el-button
        ></el-form
      >
      <el-form inline class="annual-export">
        <el-form-item label="累计学年">
          <el-select v-model="annualYear" clearable placeholder="当前学年" style="width: 140px" :disabled="busy">
            <el-option v-for="n in 3" :key="n" :value="n" :label="'第' + n + '学年'" />
          </el-select>
        </el-form-item>
        <el-form-item label="累计至">
          <el-date-picker v-model="annualCutoff" type="month" value-format="YYYY-MM" placeholder="最新（截至昨天）" :disabled="busy" />
        </el-form-item>
        <el-button type="primary" :loading="busy" :disabled="!exportForm.class_id" @click="exportAnnual">
          导出班级年度学分
        </el-button>
      </el-form>
      <p>年度表使用上方所选班级，包含全班学员，不受「学员」和「新增日期」限制。默认从学年开始累计至昨天，已结束的学年截止到第 12 次学习日。可选截止月份，查看当时的累计成绩。</p>
    </section>
    <section v-if="canExport" class="section">
      <strong>班级读书打卡统计</strong>
      <el-radio-group v-model="readingMode" aria-label="读书统计周期" style="margin-left: 16px">
        <el-radio-button value="week">每周统计</el-radio-button>
        <el-radio-button value="month">每月统计</el-radio-button>
      </el-radio-group>
      <p v-if="readingMode === 'month'">月报含每日打卡、个人天数和打卡率，以及各小组和全班的周、月汇总。本月统计至昨天，按工作日（含调休）计算，休息日不计。学习分享率待补充。</p>
      <p v-else>按已保存的读书来源导出分组统计表，含每日打卡、个人完成率、小组完成率及汇总。选择同一自然周的日期，跨月分段导出；按工作日日历计算（含调休），无需先入账。</p>
      <p>无已保存来源的周，导出表会标注「待同步」，完成率显示「待核对」。同步或上传读书来源后可重新导出。</p>
      <el-form inline>
        <el-form-item label="统计班级"><el-select v-model="weeklyForm.class_id" filterable placeholder="选择班级">
          <el-option v-for="c in exportClasses" :key="c.id" :value="c.id" :label="c.center_name ? `${c.name} · ${c.center_name}` : c.name" />
        </el-select></el-form-item>
        <el-form-item v-if="readingMode === 'month'" label="统计月份">
          <el-date-picker v-model="readingMonth" type="month" value-format="YYYY-MM" placeholder="选择月份" />
        </el-form-item>
        <el-form-item v-else label="统计日期"><el-date-picker v-model="weeklyForm.occurred_from" type="date" value-format="YYYY-MM-DD" placeholder="开始日期" />
          <span>至</span><el-date-picker v-model="weeklyForm.occurred_to" type="date" value-format="YYYY-MM-DD" placeholder="结束日期" />
        </el-form-item>
        <el-button :disabled="busy" @click="loadWeeklyRoster">添加本次统计临时暂停</el-button>
        <el-button v-if="readingMode === 'week' && canSyncReading" :disabled="busy || syncActive" @click="syncWeeklyReading">同步更新</el-button>
        <el-button v-if="readingMode === 'month'" type="primary" :loading="busy" @click="exportMonthlyReading">导出每月读书打卡 Excel</el-button>
        <el-button v-else type="primary" :loading="busy" @click="exportWeeklyReading">导出每周读书打卡 Excel</el-button>
      </el-form>
      <p v-if="readingMode === 'week' && canSyncReading && (syncReceipt || syncNotice)" aria-live="polite">
        {{ syncNotice || (syncReceipt?.empty_report ? "已同步，学习平台官网在该区间无记录" : syncLabels[syncReceipt?.status || "MISSING"]) }}
        <template v-if="syncReceipt?.saved_rows !== undefined && !syncReceipt.empty_report">。已保存 {{ syncReceipt.saved_rows }} 条</template>
        <template v-if="syncReceipt?.posting_completed && syncReceipt.posted_entries !== undefined">，已入账 {{ syncReceipt.posted_entries }} 条</template>
        <template v-if="syncReceipt?.unmatched_rows">，{{ syncReceipt.unmatched_rows }} 条待核对</template>
      </p>
      <p v-if="weeklyPauses.length">临时暂停用于参加课程等特殊情况，只影响本次统计的应打卡天数。可指定部分日期，不改变档案、原始记录和学分；无需填写病情等私人信息。</p>
      <el-form v-for="(pause, index) in weeklyPauses" :key="index" inline>
        <el-form-item label="临时暂停学员"><el-select v-model="pause.member_id" filterable placeholder="选择学员">
          <el-option v-for="m in weeklyMembers" :key="m.id" :value="m.id" :label="`${m.name} · ${m.group_name} · ${m.member_code}`" />
        </el-select></el-form-item>
        <el-form-item label="暂停日期"><el-date-picker v-model="pause.occurred_from" type="date" value-format="YYYY-MM-DD" placeholder="暂停开始" />
          <span>至</span><el-date-picker v-model="pause.occurred_to" type="date" value-format="YYYY-MM-DD" placeholder="暂停结束" />
        </el-form-item>
        <el-form-item label="原因"><el-select v-model="pause.reason"><el-option label="参加课程" value="COURSE" /><el-option label="临时特殊情况" value="TEMPORARY" /></el-select></el-form-item>
        <el-button :disabled="busy" @click="weeklyPauses.splice(index, 1)">移除</el-button>
      </el-form>
    </section>
    <section v-if="canExport" class="section">
      <strong>班会评选统计</strong>
      <p>导出小组评比和班级学分表。学分统计至所选月末，本月截至昨天。教学目标达成率和班会作业提交率在表内补录，数据齐全后显示参考排名。</p>
      <el-form inline>
        <el-form-item label="统计月份">
          <el-date-picker v-model="evaluationForm.month" type="month" value-format="YYYY-MM" placeholder="选择月份" :disabled="busy" />
        </el-form-item>
        <el-form-item label="班级">
          <el-select v-model="evaluationForm.class_id" filterable placeholder="选择班级" :disabled="busy">
            <el-option v-for="c in exportClasses" :key="c.id" :value="c.id" :label="c.center_name ? `${c.name} · ${c.center_name}` : c.name" />
          </el-select>
        </el-form-item>
        <el-button :loading="busy" :disabled="!evaluationForm.class_id || !evaluationForm.month" @click="exportEvaluation()">
          导出班会评选表
        </el-button>
      </el-form>
    </section>
    <section v-if="canExport" class="section">
      <strong>分中心月度核心数据</strong>
      <p>每月1日上午9:30（北京时间）自动生成各分中心上月核心数据，保留吴江模板的六张表、配色和分区。已生成文件直接下载；其他月份首次在后台生成，本月截至昨天，缺失资料留空。数据更新后请点击“刷新数据”重新生成，完成后再导出。</p>
      <el-form inline>
        <el-form-item label="分中心"><el-select v-model="monthlyForm.center_id" filterable placeholder="选择分中心" :disabled="busy">
          <el-option v-for="c in exportCenters" :key="c.id" :value="c.id" :label="c.name" />
        </el-select></el-form-item>
        <el-form-item label="统计月份"><el-date-picker v-model="monthlyForm.month" type="month" value-format="YYYY-MM" placeholder="选择月份" :disabled="busy" /></el-form-item>
        <el-button :loading="busy" :disabled="monthlyGenerating" @click="refreshMonthlyCore">刷新数据</el-button>
        <el-button type="primary" :loading="busy" :disabled="monthlyGenerating" @click="exportMonthlyCore">导出核心数据</el-button>
      </el-form>
      <p v-if="monthlyForm.center_id">{{ monthlyStatusText }}<span v-if="monthlyState?.generated_at">（生成时间：{{ monthlyState.generated_at.slice(0,19).replace('T',' ') }}）</span></p>
    </section>
    <section v-if="canManage" class="section">
      <strong>上传10月以后的学习记录</strong>
      <p v-if="form.kind === 'DAILY_READING'">
        ①选择班级 → ②上传该班原始读书打卡表 → ③检查预计学分并保存来源 →
        ④生成结算、核对每人分数、确认入账。
      </p>
      <p v-else>
        ①选择班级下载预填名册的模板 → ②填写实际签到或已评定优秀的分享 →
        ③上传检查并保存来源 → ④生成结算、核对每人分数、确认入账。
      </p>
      <el-alert
        v-if="state && !state.storage_available"
        :title="
          state.setup_incomplete
            ? '存储准备曾中断，请由技术人员核对结构后修复。'
            : '管理员准备来源存储后，即可保存上传记录。'
        "
        type="warning"
        :closable="false"
      />
      <el-button v-if="state?.setup_allowed" :disabled="busy" @click="setup"
        >准备来源存储</el-button
      >
      <el-form label-width="120px" class="upload-form">
        <el-form-item label="班级"
          ><el-select
            v-model="form.class_id"
            filterable
            :disabled="busy"
            placeholder="选择班级"
            ><el-option
              v-for="c in state?.classes"
              :key="c.id"
              :label="c.center_name ? `${c.name} · ${c.center_name}` : c.name"
              :value="c.id" /></el-select
        ></el-form-item>
        <el-form-item label="记录类型"
          ><el-radio-group v-model="form.kind" :disabled="busy"
            ><el-radio-button value="CLASS_MEETING"
              >班会线下签到</el-radio-button
            ><el-radio-button value="DAILY_READING">读书打卡</el-radio-button
            ><el-radio-button value="EXCELLENT_SHARE"
              >优秀分享</el-radio-button
            ></el-radio-group
          ><el-button
            v-if="form.kind !== 'DAILY_READING'"
            :disabled="busy || !form.class_id"
            @click="getTemplate"
            >下载本班模板</el-button
          ></el-form-item
        >
        <template v-if="form.kind === 'CLASS_MEETING'"
          ><el-form-item label="本次学习日"
            ><el-select
              v-model="form.cycle_id"
              :disabled="busy"
              placeholder="选择本班学习日"
              ><el-option
                v-for="c in cycles"
                :key="c.id"
                :value="c.id"
                :label="`第${c.learning_cycle_index}期${c.actual_class_meeting_at ? '（已举办）' : ''}`" /></el-select></el-form-item
          ><el-form-item label="实际开始时间"
            ><el-date-picker
              v-model="form.actual_start"
              :disabled="busy"
              type="datetime"
              value-format="YYYY-MM-DD HH:mm:ss"
              placeholder="实际举办时间（北京时间）"
          /></el-form-item>
          <p>
            上午、下午、空巴分别填写到场、迟到、早退、请假或缺席。正式结算将学分记入所选学习周期。班级期数按签到现场管理中的班会活动结束日期推进。原扫码记录与表格不一致时，先到签到管理核对。
          </p></template
        >
        <p v-else-if="form.kind === 'DAILY_READING'">
          直接上传“读书会打卡统计列表.xlsx”，无需改成新模板。系统按姓名和脱敏账户核对学长；按原表提供的日期，录音为按时完成、提前完成或过期完成时每人每天计1分。未提交只保存原表，之后完成可重新上传补录。
        </p>
        <p v-else>
          仅填写已经评定优秀的分享；每次分享填写一个编号，例如20261009-01，重复上传沿用原编号。系统保留月度计分上限。
        </p>
        <div v-if="form.kind === 'DAILY_READING'" class="calendar-status">
          <p v-if="state?.reading_calendar.status === 'PUBLISHED'">
            2026年读书日期日历已发布，覆盖{{
              state.reading_calendar.day_count
            }}天。
          </p>
          <template v-else
            ><p>
              2026年日期日历尚未准备，管理员可使用系统已核准的年度日历补齐，再检查读书表格。
            </p>
            <el-button
              v-if="permissions.includes('plans:business_calendar_manage')"
              :disabled="busy"
              @click="prepareCalendar"
              >准备2026年日期日历</el-button
            ></template
          >
        </div>
        <el-form-item label="来源备注（选填）"
          ><el-input
            v-model="form.source_note"
            :disabled="busy"
            type="textarea"
            maxlength="1000"
            placeholder="可留空；如有特殊情况，可补充说明"
        /></el-form-item>
        <el-form-item label="填写后的表格"
          ><input
            type="file"
            accept=".xlsx"
            :disabled="busy"
            aria-label="选择学分来源表格"
            @change="choose"
        /></el-form-item>
        <el-form-item
          ><el-button
            type="primary"
            :loading="busy"
            :disabled="!file || !form.class_id"
            @click="check"
            >检查表格与预计学分</el-button
          ><el-button
            :disabled="
              busy ||
              !preview?.fingerprint ||
              !state?.storage_available ||
              !canImport
            "
            @click="register"
            >保存来源</el-button
          ></el-form-item
        >
      </el-form>
      <template v-if="preview"
        ><p>
          共{{ preview.row_count }}行，{{
            preview.error_count
          }}行需修正{{ form.kind === 'DAILY_READING' ? '（保存时跳过，不参与结算）' : '' }}，预计新增{{
            preview.proposed_points
          }}分。保存来源后再生成正式结算预览，规则与账本会重新核对。
        </p>
        <el-table :data="preview.rows" max-height="420"
          ><el-table-column
            prop="excel_row"
            label="Excel行"
            width="85"
          /><el-table-column
            prop="member_code"
            label="学长编号"
            width="145"
          /><el-table-column
            prop="member_name"
            label="姓名"
            width="100"
          /><el-table-column
            prop="occurred_on"
            label="日期"
            width="120"
          /><el-table-column
            prop="proposed_points"
            label="预计学分"
            width="100"
          /><el-table-column label="原表记录" min-width="200"
            ><template #default="{ row }">{{
              sourceDetails(row)
            }}</template></el-table-column
          ><el-table-column label="结果" width="160"
            ><template #default="{ row }">{{
              row.errors?.length
                ? (form.kind === 'DAILY_READING' ? "将跳过 · 需修正" : "需修正")
                : rowStatuses[row.credit_status] || "待核对"
            }}</template></el-table-column
          ><el-table-column label="原因"
            ><template #default="{ row }">{{
              row.errors?.join("；") ||
              reasons(row.credit_reasons) ||
              "核对通过"
            }}</template></el-table-column
          ></el-table
        ></template
      >
      <p>
        保存来源 → 生成结算 → 核对每位学长的学分 → 确认入账。无效记录与已计分来源会跳过，只有确认入账才会增加正式学分。
      </p>
      <h3>班级确认学分入账记录</h3>
      <p>默认显示最近7天保存的来源；时间按北京时间的保存日期查询。</p>
      <el-form inline @submit.prevent="queryImports">
        <el-form-item label="班级"><el-select v-model="importFilters.class_id" clearable placeholder="全部班级" style="width: 220px"><el-option v-for="item in state?.classes || []" :key="item.id" :label="item.name" :value="item.id" /></el-select></el-form-item>
        <el-form-item label="记录类型"><el-select v-model="importFilters.kind" clearable placeholder="全部类型" style="width: 170px"><el-option v-for="(label, key) in labels" :key="key" :label="label" :value="key" /></el-select></el-form-item>
        <el-form-item label="状态"><el-select v-model="importFilters.status" clearable placeholder="全部状态" style="width: 180px"><el-option v-for="(label, key) in importStatusOptions" :key="key" :label="label" :value="key" /></el-select></el-form-item>
        <el-form-item label="保存时间"><el-date-picker v-model="importFilters.created_from" type="date" value-format="YYYY-MM-DD" placeholder="开始日期" /><span>至</span><el-date-picker v-model="importFilters.created_to" type="date" value-format="YYYY-MM-DD" placeholder="结束日期" /></el-form-item>
        <el-form-item><el-button type="primary" :loading="importLoading" @click="queryImports">查询</el-button><el-button :disabled="importLoading" @click="resetImports">重置</el-button></el-form-item>
      </el-form>
      <el-table
        v-loading="importLoading"
        :data="state?.imports || []"
        row-key="id"
        empty-text="当前筛选条件下暂无记录"
        ><el-table-column
          prop="class_name"
          label="班级"
          width="160"
        /><el-table-column label="来源" min-width="230"
          ><template #default="{ row }"
            >{{ labels[row.source_kind] }}<br />{{ row.original_filename }}（{{
              row.row_count
            }}行）<small v-if="row.duplicate_upload_count > 1"> · 重复来源{{ row.duplicate_upload_count }}次，合并展示，不重复计分</small></template
          ></el-table-column
        ><el-table-column label="结算状态" min-width="170"
          ><template #default="{ row }">{{
            batchSummary(row)
          }}</template></el-table-column
        ><el-table-column label="操作" min-width="340"
          ><template #default="{ row }"
            ><el-button link @click="show(row)">查看来源</el-button
            ><el-button
              link
              :disabled="busy || row.source_only"
              @click="act(row, 'generate')"
              >生成结算</el-button
            ><el-button
              link
              type="primary"
              :disabled="busy || !eligible(row)"
              @click="act(row, 'confirm')"
              >确认入账</el-button
            ></template
          ></el-table-column
        ></el-table
      >
    </section>
    <el-pagination v-if="state?.pagination" :current-page="importPage" :page-size="20" :total="state.pagination.total" :disabled="importLoading" layout="total, prev, pager, next" @current-change="turnImportPage" />
    <el-dialog
      :model-value="!!detail"
      title="学习记录与结算结果"
      width="85%"
      :close-on-click-modal="!posting"
      :close-on-press-escape="!posting"
      :show-close="!posting"
      @update:model-value="detail = undefined"
      ><template v-if="detail"
        ><p>
          {{ detail.class_name }} · {{ detail.original_filename }}<span v-if="detail.source_note"> · {{ detail.source_note }}</span>
        </p>
        <p>
          {{ periodLabel(detail) }} · 结算涉及{{ detail.member_count }}人 · {{ detail.row_count }}行原表记录。
          预计新增 {{ detail.settlement_summary.proposed_points }} 分，已入账 {{ detail.settlement_summary.posted_points }} 分。
          <el-button v-if="!detail.batches.length && !detail.source_only" :disabled="busy" @click="act(detail, 'generate')">生成结算</el-button>
          <el-button v-if="detail.batches.length" type="primary" :loading="posting" :disabled="busy || !eligible(detail)" @click="act(detail, 'confirm')">{{ posting ? "提交任务中" : detail.posting_progress?.completed ? "已完成入账" : jobActive(detail) ? "后台处理中" : Number(detail.settlement_summary.posted_points) > 0 ? "继续入账" : "确认入账" }}</el-button>
          <el-button :disabled="busy" @click="refreshDetail">刷新进度</el-button>
          <el-button v-if="detail.posting_job?.status === 'PENDING'" :disabled="busy" @click="act(detail, 'confirm')">重新触发已确认任务</el-button>
          <el-button v-if="jobActive(detail)" :disabled="busy || detail.posting_job?.pause_requested" @click="pausePostingJob">{{ detail.posting_job?.pause_requested ? "当前小段完成后暂停" : "暂停后台任务" }}</el-button>
          <el-button v-if="detail.posting_progress?.state === 'POSTING' && canReconcile" :disabled="busy" @click="recover">核对中断状态</el-button>
        </p>
        <el-alert v-if="error" :title="error" type="error" :closable="false" show-icon />
        <el-alert v-if="detail.posting_job" :title="jobLabels[detail.posting_job.status] + (jobActive(detail) ? '。任务已保存在服务器，可关闭或刷新页面；服务器只续跑本次已确认的任务，完成后停止。' : detail.posting_job.status === 'NEEDS_REVIEW' ? '。已入账结果保留，请核对进度及批次状态后再确认继续。' : '')" :type="detail.posting_job.status === 'NEEDS_REVIEW' ? 'warning' : 'info'" :closable="false" show-icon />
        <el-alert v-if="detail.posting_progress?.state === 'POSTING' && !posting" title="后台仍在入账，请刷新查看进度，不需要重新上传。若超过30分钟没有新进度，可由有对账权限的人员点击“核对中断状态”。" type="warning" :closable="false" show-icon />
        <p v-if="detail.posting_progress">已入账 {{ detail.posting_progress.posted_entries }} / {{ detail.posting_progress.total_entries }} 笔，剩余 {{ detail.posting_progress.remaining_entries }} 笔。{{ jobActive(detail) ? "后台分段处理，每段成功后保存进度；本页自动刷新。" : "" }}</p>
        <el-table v-if="detail.batches.length" :data="detail.member_results || []" max-height="420" empty-text="请先生成结算，即可查看每位学长的学分">
          <el-table-column prop="member_name" min-width="120" label="姓名" />
          <el-table-column prop="member_code" min-width="145" label="学长编号" />
          <el-table-column prop="credit_count" min-width="100" label="计分笔数" />
          <el-table-column prop="proposed_points" min-width="140" label="预计新增学分" />
          <el-table-column prop="posted_points" min-width="140" label="已入账学分" />
          <el-table-column prop="blocked_count" min-width="110" label="跳过待核对" />
        </el-table>
        <el-collapse>
          <el-collapse-item title="按日期查看结算与原表记录" name="dates">
        <el-table :data="detail.batches">
          <el-table-column label="学习日期"><template #default="{ row }">{{ periodLabel(row) }}</template></el-table-column>
          <el-table-column prop="member_count" label="计分人数" />
          <el-table-column prop="proposed_entry_count" label="计分笔数" />
          <el-table-column label="状态"><template #default="{ row }">{{ row.proposed_entry_count ? (statuses[row.status] || "待核对") : "无新增学分" }}</template></el-table-column>
          <el-table-column prop="proposed_points" min-width="140" label="预计学分" />
          <el-table-column prop="posted_points" min-width="140" label="已入账" />
          <el-table-column prop="blocked_count" min-width="110" label="待核对" />
        </el-table
        ><el-table :data="detail.rows" max-height="420"
          ><el-table-column
            prop="excel_row"
            label="Excel行"
            width="85"
          /><el-table-column
            prop="member_code"
            label="学长编号"
            width="145"
          /><el-table-column
            prop="member_name"
            label="姓名"
            width="100"
          /><el-table-column
            prop="occurred_on"
            label="日期"
            width="160"
          /><el-table-column label="原表记录" min-width="200"
            ><template #default="{ row }">{{
              sourceDetails(row)
            }}</template></el-table-column
          ><el-table-column label="来源编号／场次"
            ><template #default="{ row }">{{
              slotLabel(row.source_reference)
            }}</template></el-table-column
          ></el-table
        >
        <p>
          已有学分不会重复计入；系统保留来源和内部结算编号供追溯。部分失败请核对后再次点击“确认入账”，将继续处理未入账条目。
        </p></el-collapse-item></el-collapse></template
      ></el-dialog
    >
  </el-card>
</template>
<style scoped>
.source-card {
  margin-bottom: 16px;
}
.heading {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 16px;
}
.section + .section {
  border-top: 1px solid var(--el-border-color);
  margin-top: 20px;
  padding-top: 20px;
}
p {
  color: var(--el-text-color-regular);
  line-height: 1.7;
}
.upload-form {
  margin-top: 16px;
  max-width: 980px;
}
.el-select {
  min-width: 220px;
}
.el-button {
  margin-left: 8px;
}
.el-date-editor {
  margin: 0 8px;
}
</style>
