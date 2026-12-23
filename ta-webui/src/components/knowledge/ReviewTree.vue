<script setup lang="ts">
import AppIcon from "@/components/ui/AppIcon.vue";
import StatusBadge from "@/components/ui/StatusBadge.vue";
import type { NodeSummary } from "@/types/index.ts";
import { reviewStatusBadge } from "@/utils/labels.ts";

defineOptions({ name: "ReviewTree" });

defineProps<{
  nodes: NodeSummary[];
  activeId: string | null;
}>();

const emit = defineEmits<{ select: [node: NodeSummary] }>();
</script>

<template>
  <ul class="space-y-1">
    <li v-for="node in nodes" :key="node.id">
      <button
        v-if="node.children.length === 0"
        type="button"
        class="flex w-full items-center gap-2 rounded-md px-2 py-1.5 text-left text-xs transition"
        :class="
          activeId === node.id
            ? 'bg-slate-100 font-medium text-slate-900'
            : 'text-slate-600 hover:bg-slate-50'
        "
        @click="emit('select', node)"
      >
        <span class="min-w-0 flex-1 truncate">{{ node.title }}</span>
        <StatusBadge :badge="reviewStatusBadge(node.review_status)" class="shrink-0" />
      </button>

      <details v-else open class="group">
        <summary
          class="flex cursor-pointer list-none items-center gap-1.5 rounded-md px-2 py-1.5 text-[11px] font-medium tracking-wide text-slate-400 transition hover:bg-slate-50"
        >
          <AppIcon name="chevron_right" class="shrink-0 text-[14px] transition group-open:rotate-90" />
          <span class="min-w-0 flex-1 truncate">{{ node.title }}</span>
        </summary>
        <ReviewTree
          :nodes="node.children"
          :active-id="activeId"
          class="ml-3 border-l border-slate-100 pl-2"
          @select="emit('select', $event)"
        />
      </details>
    </li>
  </ul>
</template>
