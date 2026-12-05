<script setup lang="ts">
import { ref, watch } from "vue";
import { ElMessage } from "element-plus";
import { hasPerms } from "@/utils/auth";
import { getClassTeachingGoals, importClassTeachingGoals, type TeachingGoalImportPreview } from "@/api/learning-plan-management";

const props = defineProps<{ classId: string }>();
const report = ref<Awaited<ReturnType<typeof getClassTeachingGoals>>["data"]>();
const loading = ref(false);
const error = ref(false);
const formatRate = (value: number | null) =>
  value === null ? "—" : `${(value * 100).toFixed(1)}%`;

const refresh = ref(0);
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
      <p>班级在册 {{ report.roster_count }} 人</p>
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
.import-box { margin: 12px 0; padding: 12px; border: 1px solid var(--el-border-color); }
.import-box input { margin: 0 12px; }
</style>
