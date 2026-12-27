import type { DailyPolicy, ModuleStageKind } from '../types'

export type ModuleNavigation = {
  kind: ModuleStageKind
  title: string
  zone: string
  advanced: boolean
  cost: number
}

export const moduleStageLabels: Record<ModuleStageKind, string> = {
  intermezzi: '插曲',
  side: '别传',
  special: '特殊主题曲 R8',
}

export function navigationText(nav: ModuleNavigation) {
  return [moduleStageLabels[nav.kind], nav.title, nav.zone, nav.advanced && '普通难度',
    nav.cost + ' 理智'].filter(Boolean).join(' · ')
}

export function missingNavigation(nav: ModuleNavigation, p: DailyPolicy) {
  const missing = []
  if (!p.module_stage_kinds.includes(nav.kind)) missing.push(moduleStageLabels[nav.kind])
  if (nav.advanced && !p.module_allow_ex) missing.push('EX / HX 普通难度')
  if (nav.cost === 0 && !p.module_allow_zero_cost) missing.push('零理智关卡')
  return missing.join('、')
}
