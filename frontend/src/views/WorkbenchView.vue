<template>
  <section class="page" :data-module="meta.key">
    <header class="page-head">
      <div>
        <h2>{{ meta.name }}</h2>
        <p class="page-desc">{{ meta.desc }}</p>
      </div>
      <div class="page-actions">
        <button class="btn primary" data-testid="open-create" type="button" @click="openCreate">
          登记{{ meta.entity }}
        </button>
        <button class="btn" data-testid="export" type="button" @click="exportRows">
          导出{{ meta.name }}清单
        </button>
        <button
          v-if="meta.key === 'lock_booking'"
          class="btn"
          data-testid="wind-batches"
          type="button"
          @click="loadWindBatches"
        >
          过闸防风批次单
        </button>
      </div>
    </header>

    <div class="stat-row">
      <article v-for="item in stats" :key="item.label" class="stat-card">
        <span class="stat-label">{{ item.label }}</span>
        <strong class="stat-value">{{ item.value }}</strong>
      </article>
    </div>

    <p class="status-legend">
      <span v-for="item in statusSummary" :key="item.status" class="legend-item">
        {{ item.status }}：{{ item.count }}
      </span>
    </p>

    <form class="filter-bar" @submit.prevent="reload">
      <label v-for="field in filterFields" :key="field" class="filter-item">
        <span>{{ field }}</span>
        <input v-model="filters[field]" :data-testid="`filter-${field}`" :placeholder="`按${field}检索`" />
      </label>
      <button class="btn" data-testid="query" type="submit">查询</button>
      <button class="btn ghost" data-testid="reset" type="button" @click="resetFilters">重置条件</button>
    </form>

    <table class="data-table">
      <thead>
        <tr>
          <th v-for="column in meta.fields" :key="column">{{ column }}</th>
          <th>当前状态</th>
          <th>可执行动作</th>
        </tr>
      </thead>
      <tbody>
        <tr v-for="row in rows" :key="String(row.id)" :data-testid="`row-${row.id}`" :data-status="String(row.status)">
          <td v-for="column in meta.fields" :key="column">{{ row[column] ?? '—' }}</td>
          <td>{{ row.status }}</td>
          <td class="row-actions">
            <button
              v-for="action in meta.actions"
              :key="action"
              class="link"
              type="button"
              :data-testid="`action-${row.id}-${action}`"
              @click="runAction(action, row)"
            >
              {{ action }}
            </button>
            <button
              v-if="meta.key === 'lock_booking'"
              class="link"
              type="button"
              :data-testid="`wind-batch-${row.id}`"
              @click="openWindBatch(row)"
            >
              防风批次单
            </button>
          </td>
        </tr>
        <tr v-if="!rows.length">
          <td :colspan="meta.fields.length + 2" class="empty-state">
            暂无{{ meta.name }}数据，可先登记{{ meta.entity }}
          </td>
        </tr>
      </tbody>
    </table>

    <div v-if="windSheet" class="modal-backdrop" data-testid="wind-sheet-modal">
      <section class="modal">
        <h3>过闸防风批次单 · {{ windSheet.批次号 || '—' }}</h3>
        <p class="page-desc">
          船闸 {{ windSheet.船闸名称 || '—' }} · 闸次 {{ windSheet.闸次 || '—' }} ·
          航段 {{ windSheet.航段 || '—' }} ·
          预警航段 {{ windSheet.预警航段 || '—' }} ·
          有效时段 {{ windSheet.有效时段 || '—' }}
        </p>
        <table class="data-table">
          <thead>
            <tr><th>船型</th><th>上限</th><th>实际通过</th><th>剩余位置</th></tr>
          </thead>
          <tbody>
            <tr v-for="state in ['空载', '重载', '未知']" :key="state" :data-testid="`wind-type-${state}`">
              <td>{{ state }}</td>
              <td>{{ sheetStats[state]?.上限 ?? '—' }}</td>
              <td>{{ sheetStats[state]?.实际通过 ?? 0 }}</td>
              <td>{{ sheetStats[state]?.剩余位置 ?? '—' }}</td>
            </tr>
          </tbody>
        </table>
        <table class="data-table">
          <thead>
            <tr><th>船名</th><th>船型</th><th>留位序号</th><th>申请通过时间</th></tr>
          </thead>
          <tbody>
            <tr v-for="vessel in sheetVessels" :key="String(vessel.booking_id)">
              <td>{{ vessel.船名 }}</td>
              <td>{{ vessel.载重状态 }}</td>
              <td>{{ vessel.留位序号 }}</td>
              <td>{{ vessel.申请通过时间 }}</td>
            </tr>
          </tbody>
        </table>
        <p v-if="windSheetConflicts.length" class="error-text">
          本批次存在冲突：{{ windSheetConflicts.join('；') }}
        </p>
        <div class="page-actions">
          <button class="btn" data-testid="close-wind-sheet" type="button" @click="windSheet = null">关闭</button>
        </div>
      </section>
    </div>

    <div v-if="windBatches" class="modal-backdrop" data-testid="wind-batches-modal">
      <section class="modal">
        <h3>过闸防风批次单汇总</h3>
        <table class="data-table">
          <thead>
            <tr>
              <th>批次号</th><th>闸次</th><th>空载（上限/通过/剩余）</th>
              <th>重载（上限/通过/剩余）</th><th>实际通过艘数</th><th>结论</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="sheet in sheetsOf" :key="String(sheet.批次号)" :data-testid="`wind-row-${sheet.批次号}`">
              <td>{{ sheet.批次号 }}</td>
              <td>{{ sheet.闸次 }}</td>
              <td>{{ typeSummary(sheet, '空载') }}</td>
              <td>{{ typeSummary(sheet, '重载') }}</td>
              <td>{{ sheet.实际通过艘数 }}</td>
              <td>{{ sheet.合规 ? '合规' : '有冲突' }}</td>
            </tr>
            <tr v-if="!sheetsOf.length">
              <td colspan="6" class="empty-state">暂无已确认过闸申请</td>
            </tr>
          </tbody>
        </table>
        <div class="page-actions">
          <button class="btn" data-testid="close-wind-batches" type="button" @click="windBatches = null">关闭</button>
        </div>
      </section>
    </div>

    <div v-if="showCreate" class="modal-backdrop" data-testid="create-modal">
      <form class="modal" @submit.prevent="submitCreate">
        <h3>登记{{ meta.entity }}</h3>
        <label v-for="field in meta.fields" :key="field" class="create-field">
          <span>{{ field }}</span>
          <input v-model="createValues[field]" :data-testid="`create-${field}`" required />
        </label>
        <!-- 跨模块引用字段输入 -->
        <label v-for="ref in refFields" :key="ref" class="create-field">
          <span>{{ ref }}</span>
          <input v-model="createValues[ref]" :data-testid="`create-${ref}`" :placeholder="`关联${ref}`" />
        </label>
        <div class="page-actions">
          <button class="btn" type="button" @click="showCreate = false">取消</button>
          <button class="btn primary" data-testid="submit-create" type="submit" :disabled="creating">
            {{ creating ? '提交中…' : '确认登记' }}
          </button>
        </div>
      </form>
    </div>

    <p v-if="lastCheck" class="status-legend" data-testid="crosswind-result">
      <span :class="lastCheck.allowed ? '' : 'error-text'">{{ lastCheck.message }}</span>
    </p>

    <footer class="page-foot">
      <span>共 {{ total }} 条{{ meta.name }}记录</span>
      <span v-if="errorMessage" class="error-text">{{ errorMessage }}</span>
    </footer>
  </section>
</template>

<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'

import {
  createEntry,
  downloadEntries,
  listEntries,
  moduleMeta,
  runAction as applyAction,
} from '@/api/backend-service'
import { fetchJson } from '@/api/client'
import type { EntryRow } from '@/data/types'

const props = defineProps<{ moduleKey: string }>()
const meta = moduleMeta(props.moduleKey)
const rows = ref<EntryRow[]>([])
const total = ref(0)
const errorMessage = ref('')
const filters = ref<Record<string, string>>({})
const filterFields = meta.fields.slice(0, 3)
const showCreate = ref(false)
const creating = ref(false)
const createValues = ref<Record<string, string>>({})
const lastCheck = ref<{ allowed: boolean; message: string } | null>(null)

// 跨模块引用字段（从模块配置读取）
const refFieldMap: Record<string, string[]> = {
  vessel: [],
  crew: ['vessel_id'],
  route: [],
  voyage: ['vessel_id', 'route_id'],
  lock_booking: ['voyage_id', 'vessel_id', 'route_id'],
  cargo_manifest: ['voyage_id'],
  load_plan: ['voyage_id', 'cargo_manifest_id'],
  fuel_supply: ['vessel_id', 'voyage_id'],
  port_berth: ['vessel_id', 'voyage_id'],
  water_gauge: ['route_id'],
  weather_alert: ['route_id'],
  cargo_damage: ['voyage_id', 'cargo_manifest_id'],
  maintenance: ['vessel_id'],
  toll_fee: ['voyage_id', 'vessel_id'],
  ais_track: ['voyage_id', 'vessel_id'],
  incident_log: ['voyage_id', 'route_id'],
  discharge: ['voyage_id', 'cargo_manifest_id'],
  season_ban: ['route_id'],
}
const refFields = computed(() => refFieldMap[meta.key] ?? [])

// Pipeline 面板
const pipelineData = ref<unknown>(null)
const showPipeline = ref(false)
const pipelineLabels: Record<string, { label: string; path: string }> = {
  voyage: { label: '航次全程跟踪', path: '/api/pipeline/voyage/' },
  vessel: { label: '船舶运营全景', path: '/api/pipeline/vessel/' },
  cargo_damage: { label: '货损追溯链', path: '/api/pipeline/damage/' },
  route: { label: '航线安全状态', path: '/api/pipeline/route/' },
  cargo_manifest: { label: '运单装卸核验', path: '/api/pipeline/manifest/' },
}

async function loadPipeline(row: EntryRow) {
  const info = pipelineLabels[meta.key]
  if (!info) return
  try {
    pipelineData.value = await fetchJson(`${info.path}${row.id}/full-track`)
    showPipeline.value = true
  } catch {
    pipelineData.value = null
  }
}

// 过闸防风批次单 + 单条船侧风闸次校验
const windBatches = ref<Record<string, unknown> | null>(null)
const windSheet = ref<Record<string, unknown> | null>(null)

type SheetStats = Record<string, { 上限: number | null; 实际通过: number; 剩余位置: number | null }>

function sheetKey(row: Record<string, unknown>): string {
  return String(row.id)
}

async function loadWindBatches() {
  errorMessage.value = ''
  try {
    windBatches.value = await fetchJson<Record<string, unknown>>('/api/wind/batches')
  } catch (error) {
    errorMessage.value = error instanceof Error ? error.message : '过闸防风批次单读取失败'
  }
}

async function openWindBatch(row: EntryRow) {
  errorMessage.value = ''
  try {
    windSheet.value = await fetchJson<Record<string, unknown>>(`/api/wind/lock/${row.id}/batch`)
    windBatches.value = null
  } catch (error) {
    errorMessage.value = error instanceof Error ? error.message : '过闸防风批次单出具失败'
  }
}

const sheetsOf = computed(() => (windBatches.value?.sheets ?? []) as Record<string, unknown>[])
const sheetStats = computed(() => (windSheet.value?.船型统计 ?? {}) as SheetStats)
const sheetVessels = computed(() => (windSheet.value?.船舶 ?? []) as Record<string, unknown>[])
const windSheetConflicts = computed(() => {
  const items = (windSheet.value?.冲突 ?? []) as { 说明?: string }[]
  return items.map((item) => item.说明 ?? '').filter(Boolean)
})

function typeSummary(sheet: Record<string, unknown>, state: string): string {
  const stats = (sheet.船型统计 ?? {}) as SheetStats
  const item = stats[state]
  if (!item) return '—'
  return `${item.上限 ?? '—'} / ${item.实际通过} / ${item.剩余位置 ?? '—'}`
}

function openCreate() {
  createValues.value = Object.fromEntries(meta.fields.map((field) => [field, '']))
  errorMessage.value = ''
  lastCheck.value = null
  showCreate.value = true
}

// 覆盖原 runAction 以显示 pipeline 提示
async function runAction(action: string, row: EntryRow) {
  errorMessage.value = ''
  lastCheck.value = null
  try {
    const result = await applyAction(meta.key, Number(row.id), action)
    if (!result.ok) throw new Error(result.message)
    if (meta.key === 'lock_booking') {
      try {
        const check = await fetchJson<{ allowed: boolean; message: string }>(
          `/api/wind/lock/${row.id}/check`,
        )
        lastCheck.value = { allowed: check.allowed, message: check.message }
      } catch {
        lastCheck.value = null
      }
    }
    // 执行成功后尝试刷新 pipeline 数据
    if (pipelineLabels[meta.key]) {
      await loadPipeline(row)
    }
    await reload()
  } catch (error) {
    errorMessage.value = error instanceof Error ? error.message : '操作失败'
  }
}

const stats = computed(() => [
  { label: meta.metrics[0], value: total.value },
  { label: meta.metrics[1], value: rows.value.filter((row) => row.status === meta.statuses[1]).length },
  {
    label: meta.metrics[2],
    value: rows.value.filter((row) => row.status === meta.statuses[meta.statuses.length - 1]).length,
  },
])
const statusSummary = computed(() =>
  meta.statuses.map((status) => ({
    status,
    count: rows.value.filter((row) => String(row.status) === status).length,
  })),
)

function resetFilters() {
  filters.value = {}
  void reload()
}

async function exportRows() {
  errorMessage.value = ''
  try {
    await downloadEntries(meta.key, filters.value)
  } catch (error) {
    errorMessage.value = error instanceof Error ? error.message : '导出失败'
  }
}

async function submitCreate() {
  creating.value = true
  errorMessage.value = ''
  try {
    const result = await createEntry(meta.key, createValues.value)
    if (!result.ok) throw new Error(result.message)
    showCreate.value = false
    await reload()
  } catch (error) {
    errorMessage.value = error instanceof Error ? error.message : '登记失败'
  } finally {
    creating.value = false
  }
}

async function reload() {
  errorMessage.value = ''
  try {
    const payload = await listEntries(meta.key, filters.value)
    rows.value = payload.items
    total.value = payload.total
  } catch (error) {
    errorMessage.value = error instanceof Error ? error.message : '业务列表读取失败'
  }
}

onMounted(reload)
</script>

<style scoped>
</style>