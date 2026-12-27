import type { DailyPolicy } from '../types'

export const MODULE_DEPLOY: Record<DailyPolicy['module_deploy'], string> = {
  balanced: '均衡部署',
  defense: '防守优先',
  rush: '输出优先',
}

export const MODULE_SKILL_TIMING: Record<DailyPolicy['module_skill_timing'], string> = {
  auto: '就绪后自动释放',
  burst: '高压波次集中释放',
  off: '不主动释放',
}

export const ACTIVITY_SHOP_OPTIONS: Array<{ id: string; label: string }> = [
  { id: 'headhunt', label: '寻访凭证' },
  { id: 'operator_tokens', label: '活动干员 / 信物' },
  { id: 'module_blocks', label: '模组数据块 / 增补仪' },
  { id: 'furniture', label: '活动限定家具' },
  { id: 't5_materials', label: 'T5 顶级材料' },
  { id: 't4_materials', label: 'T4 紫材料' },
  { id: 't3_materials', label: 'T3 蓝材料' },
  { id: 'lmd_exp_books', label: '龙门币 / 经验 / 技能书' },
  { id: 'chips_and_parts', label: '芯片助剂 / 家具零件' },
  { id: 'infinite_lmd', label: '无限池龙门币' },
]

export const GREEN_CERT_OPTIONS: Array<{ id: string; label: string }> = [
  { id: 'tier1_headhunt', label: '一层·寻访凭证' },
  { id: 'tier1_orundum', label: '一层·合成玉' },
  { id: 'tier1_recruit', label: '一层·招聘许可' },
  { id: 'tier1_lmd', label: '一层·龙门币' },
  { id: 'tier1_exp', label: '一层·作战记录' },
  { id: 'tier1_furniture', label: '一层·家具零件' },
  { id: 'tier1_books', label: '一层·技巧概要' },
  { id: 'tier2_headhunt', label: '二层·寻访凭证' },
  { id: 'tier2_recruit', label: '二层·招聘许可' },
  { id: 'tier2_orundum', label: '二层·合成玉' },
  { id: 'tier2_t3_materials', label: '二层·蓝材料(T3)' },
  { id: 'tier2_books', label: '二层·技巧概要' },
  { id: 'tier2_lmd', label: '二层·龙门币' },
  { id: 'tier2_exp', label: '二层·作战记录' },
  { id: 'tier3_materials', label: '三层·补缺材料' },
  { id: 'tier3_orundum', label: '三层·合成玉' },
]
