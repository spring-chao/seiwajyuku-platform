<script setup lang="ts">
import { computed, ref } from "vue";
import { useRoute } from "vue-router";
import { hasPerms } from "@/utils/auth";
import CheckinManagement from "./checkin-management.vue";
import ActivityRecords from "./activities.vue";

defineOptions({ name: "ActivityAdmin" });
const route = useRoute();
const canManage = computed(() => hasPerms("attendance:view"));
const canRead = computed(() => hasPerms("members:read"));
const tab = ref(route.query.view === "records" ? "records" : "manage");
const activeTab = computed({
  get: () => canManage.value && (tab.value === "manage" || !canRead.value) ? "manage" : "records",
  set: (value: string) => { tab.value = value; }
});
const review = ref<{ group: string; date: string; sessionIds: string[] }>();
function reviewActivity(target: { group: string; date: string; sessionIds: string[] }) {
  review.value = target;
  activeTab.value = "records";
}
</script>

<template>
  <section>
    <h1>活动与签到</h1>
    <el-tabs v-model="activeTab">
      <el-tab-pane v-if="canManage" label="管理活动" name="manage" lazy>
        <CheckinManagement :active="activeTab === 'manage'" @review="reviewActivity" />
      </el-tab-pane>
      <el-tab-pane v-if="canRead" label="签到明细与学分" name="records" lazy>
        <ActivityRecords :review="review" />
      </el-tab-pane>
    </el-tabs>
  </section>
</template>
