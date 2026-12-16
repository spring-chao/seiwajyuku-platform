<script setup lang="ts">
import { computed, ref, watch } from "vue";
import { ElMessage } from "element-plus";
import { hasPerms } from "@/utils/auth";
import { getAnnualGoals, exportAnnualGoals, exportClassTeachingGoals, getClassTeachingGoals, importClassTeachingGoals, type TeachingGoalImportPreview } from "@/api/learning-plan-management";

const props = defineProps<{ classId: string }>();
const report = ref<Awaited<ReturnType<typeof getClassTeachingGoals>>["data"]>();
const loading = ref(false);
const error = ref(false);
const formatRate = (value: number | null) =>
  value === null ? "—" : `${(value * 100).toFixed(1)}%`;

const exporting = ref(false);
const calendarYear = new Date(Date.now() + 8 * 3600000).getUTCFullYear();
const reportYear = ref(calendarYear);
const scope = ref<"centers" | "classes">("centers");
const center = ref("");
const annual = ref<Awaited<ReturnType<typeof getAnnualGoals>>["data"]>();
const annualLoading = ref(false);
const annualError = ref(false);
const visibleRows = computed(() => (annual.value?.[scope.value] || [])
  .filter(row => !center.value || row.center_id === center.value));
const canExportPeople = computed(() => hasPerms("exports:normal") && hasPerms("members:read"));
const downloadReport = async (annualFile: boolean, classId = props.classId, className = report.value?.class_name) => {
  if (exporting.value) return;
  const name = annualFile ? reportYear.value + "年班级及分中心" : className || "";
  exporting.value = true;
  try {
    const blob = annualFile ? await exportAnnualGoals(reportYear.value) : await exportClassTeachingGoals(classId, canExportPeople.value);
    const url = URL.createObjectURL(blob);
    const link = document.createElement("a");
    link.href = url;
    link.download = name + (annualFile ? "教学目标达成统计.xlsx" : "当前教学目标自评.xlsx");
    link.click();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  } catch {
    ElMessage.error("导出未完成，请核对班级导出权限后重试");
  } finally {
    exporting.value = false;
  }
};
const refresh = ref(0);
watch([reportYear, refresh], async ([selectedYear], _, onCleanup) => {
  let current = true;
  onCleanup(() => { current = false; });
  annual.value = undefined;
  annualLoading.value = true;
  annualError.value = false;
  try {
    const response = await getAnnualGoals(selectedYear);
    if (current) annual.value = response.data;
  } catch {
    if (current) annualError.value = true;
  } finally {
    if (current) annualLoading.value = false;
  }
}, { immediate: true });
const year = ref(1);
const file = ref<File>();
const preview = ref<TeachingGoalImportPreview>();
const busy = ref(false);
const importError = ref("");
const selectFile = (event: Event) => {
  file.value = (event.target as HTMLInputElement).files?.[0];
  preview.value = undefined;
  importError.value = "";
};
watch(year, () => { preview.value = undefined; importError.value = ""; });
const runImport = async (confirm: boolean) => {
  if (!file.value || busy.value || (confirm && !preview.value)) return;
  const form = new FormData();
  form.append("file", file.value);
  form.append("year", String(year.value));
  if (confirm) form.append("preview_id", preview.value!.preview_id);
  busy.value = true;
  importError.value = "";
  try {
    const { data } = await importClassTeachingGoals(props.classId, form);
    if (confirm) {
      preview.value = undefined;
      refresh.value++;
      ElMessage.success(`已导入 ${data.writes} 项达成记录`);
    } else {
      preview.value = data;
    }
  } catch (e: any) {
    preview.value = undefined;
    importError.value = e?.response?.data?.detail || "导入失败，请重新预览";
  } finally {
    busy.value = false;
  }
};
watch([() => props.classId, refresh], async ([classId], _, onCleanup) => {
  let current = true;
  onCleanup(() => { current = false; });
  report.value = undefined;
  loading.value = true;
  error.value = false;
  try {
    const response = await getClassTeachingGoals(classId);
    if (current) report.value = response.data;
  } catch {
    if (current) error.value = true;
  } finally {
    if (current) loading.value = false;
  }
}, { immediate: true });
</script>

<template>
  <section v-loading="loading" aria-label="三年教学目标达成">
    <div class="report-toolbar">
      <strong>教学目标达成率</strong>
      <el-select v-model="reportYear" aria-label="统计年度" style="width: 112px">
        <el-option v-for="n in calendarYear - 2025" :key="n" :value="calendarYear + 1 - n"
          :label="(calendarYear + 1 - n) + '年'" />
      </el-select>
      <el-radio-group v-model="scope">
        <el-radio-button value="centers">按分中心</el-radio-button>
        <el-radio-button value="classes">按班级</el-radio-button>
      </el-radio-group>
      <el-select v-model="center" clearable placeholder="全部分中心" style="width: 160px">
        <el-option v-for="row in annual?.centers" :key="row.center_id" :value="row.center_id" :label="row.center_name" />
      </el-select>
      <el-button :disabled="loading || busy" @click="refresh++">刷新统计</el-button>
      <el-button v-if="hasPerms('exports:normal')" type="primary" :loading="exporting"
        :disabled="!annual" @click="downloadReport(true)">导出年度汇总</el-button>
    </div>
    <el-alert v-if="annualError" type="error" :closable="false" title="年度统计加载失败，请刷新重试" />
    <el-table v-else v-loading="annualLoading" :data="visibleRows" class="group-report" max-height="460"
      empty-text="当前范围暂无班级" stripe>
      <el-table-column prop="center_name" label="分中心" fixed width="132" />
      <el-table-column v-if="scope === 'classes'" prop="class_name" label="班级" fixed width="140" />
      <el-table-column v-for="n in 12" :key="n" :label="n + '月'" width="85" align="right">
        <template #default="{ row }">{{ formatRate(row.months[n - 1]) }}</template>
      </el-table-column>
      <el-table-column label="年度达成率" width="112" fixed="right" align="right">
        <template #default="{ row }"><strong>{{ formatRate(row.annual_rate) }}</strong></template>
      </el-table-column>
      <el-table-column prop="yes" label="累计达成项" width="112" />
      <el-table-column prop="possible" label="累计应评项" width="112" />
      <el-table-column v-if="scope === 'classes' && canExportPeople" label="当前自评" fixed="right" width="136">
        <template #default="{ row }">
          <el-button link type="primary" :disabled="exporting" @click="downloadReport(false, row.class_id, row.class_name)">
            导出明细和汇总
          </el-button>
        </template>
      </el-table-column>
    </el-table>
    <p>当月实时统计，往月取该月最后一次填报或导入后的班级结果。无记录显示「—」。分中心和年度达成率按累计达成项数除以累计应评项数计算，仅统计有记录的班级和月份。</p>
    <div class="report-toolbar">
      <strong>{{ report?.class_name }} · 当前自评明细</strong>
      <el-button v-if="hasPerms('exports:normal')" :loading="exporting"
        :disabled="!report || !report.items.length" @click="downloadReport(false)">
        {{ canExportPeople ? '导出本班个人明细和汇总' : '导出本班统计' }}
      </el-button>
    </div>
    <fieldset v-if="hasPerms('plans:period_write')" :disabled="busy" class="import-box">
      <legend>导入本班达成记录</legend>
      <label>学年 <select v-model.number="year">
        <option v-for="n in 3" :key="n" :value="n">第 {{ n }} 年</option>
      </select></label>
      <input type="file" accept=".xlsx" aria-label="本班教学目标工作簿" @change="selectFile" />
      <el-button :disabled="busy || !file" @click="runImport(false)">预览导入</el-button>
      <p>按本班在册姓名匹配，可用小组区分同名学长。填 1 或「是」表示达成，填 0 或「否」表示未达成，空白保留原记录。</p>
      <p v-if="importError" role="alert">{{ importError }}</p>
      <template v-if="preview">
        <p>匹配 {{ preview.members }} 人，待导入 {{ preview.writes }} 项，已有相同答案 {{ preview.unchanged }} 项，问题 {{ preview.error_count }} 项。</p>
        <ul v-if="preview.errors.length"><li v-for="(issue, i) in preview.errors" :key="i">{{ issue }}</li></ul>
        <el-button type="primary" :disabled="busy || preview.error_count > 0 || !preview.writes" @click="runImport(true)">确认导入本班</el-button>
      </template>
    </fieldset>
    <el-alert v-if="error" type="error" :closable="false" title="教学目标统计暂时无法加载" />
    <template v-if="report">
      <p>在册 {{ report.roster_count }} 人 · 已开放 {{ report.items.length }} 项 · 达成率 {{ formatRate(report.summary.achievement_rate) }} · 填报率 {{ formatRate(report.summary.response_rate) }}</p>
      <p>按当前在册人数 × 已开放目标数统计。达成率只计已达成，填报率包含未达成。</p>
      <el-table v-if="report.items.length" :data="[report.summary, ...report.groups]" class="group-report">
        <el-table-column prop="name" label="小组" min-width="150" />
        <el-table-column prop="members" label="人数" width="72" />
        <el-table-column prop="yes" label="已达成" />
        <el-table-column prop="no" label="未达成" />
        <el-table-column prop="unanswered" label="未填写" />
        <el-table-column label="达成率">
          <template #default="{ row }">{{ formatRate(row.achievement_rate) }}</template>
        </el-table-column>
        <el-table-column label="填报率">
          <template #default="{ row }">{{ formatRate(row.response_rate) }}</template>
        </el-table-column>
      </el-table>
      <el-table :data="report.items" row-key="code" empty-text="当前暂无已开放的教学目标">
        <el-table-column prop="stage" label="学习阶段" width="100" />
        <el-table-column prop="question" label="教学目标" min-width="250" />
        <el-table-column prop="yes" label="已达成" width="82" />
        <el-table-column prop="no" label="未达成" width="82" />
        <el-table-column prop="unanswered" label="未填写" width="82" />
        <el-table-column label="达成率" width="94">
          <template #default="{ row }">{{ formatRate(row.achievement_rate) }}</template>
        </el-table-column>
        <el-table-column label="填报率" width="94">
          <template #default="{ row }">{{ formatRate(row.response_rate) }}</template>
        </el-table-column>
      </el-table>
    </template>
  </section>
</template>

<style scoped>
.report-toolbar { margin: 18px 0 12px; display: flex; align-items: center; flex-wrap: wrap; gap: 10px; }
.report-toolbar strong { margin-right: auto; }
.group-report { margin-bottom: 24px; }
.import-box { margin: 12px 0; padding: 12px; border: 1px solid var(--el-border-color); }
.import-box input { margin: 0 12px; }
</style>
