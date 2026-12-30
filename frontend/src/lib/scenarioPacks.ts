/**
 * 场景日常待办包单一事实源：
 * 供 ScheduleEditSheet、TodoTemplatesSheet、SettingsView 共用。
 */

export interface ScenarioPackItem {
  title: string
  detail: string
  rrule?: string
}

export interface ScenarioPack {
  key: string
  name: string
  hint: string
  items: ScenarioPackItem[]
}

export const SCENARIO_PACKS: readonly ScenarioPack[] = [
  {
    key: 'upward',
    name: '职场向上管理日常包',
    hint: '适合职场骨干 / 管理者维护直属上级、核心决策人与跨部门伙伴',
    items: [
      {
        title: '沉淀今日关键沟通要点',
        detail: '随手记下老板或领导的表态、偏好与交付标准，见面前 30 秒速览',
        rrule: 'FREQ=DAILY',
      },
      {
        title: '检查本周向上汇报节点',
        detail: '提前准备好关键结论、风险预案与需要拍板的事项',
        rrule: 'FREQ=WEEKLY;BYDAY=MO,TH',
      },
      {
        title: '复盘跨部门协作与承诺事项',
        detail: '把答应推进的事情和截止日期记进日程，不漏接',
        rrule: 'FREQ=DAILY',
      },
      {
        title: '补充关键人忌讳与决策习惯',
        detail: '有新的沟通雷区或关注重点，随手写进对应人物档案',
        rrule: 'FREQ=DAILY',
      },
    ],
  },
  {
    key: 'vip',
    name: '大客户与贵人维护包',
    hint: '适合大客户经理 / 业务负责人 / 创业者维系高价值客户与行业贵人',
    items: [
      {
        title: '复盘今日重点客户跟进',
        detail: '梳理今天的拜访、意向推进与待兑现承诺',
        rrule: 'FREQ=DAILY',
      },
      {
        title: '回复重要私信与微信留言',
        detail: '把核心客户与合作伙伴的消息清一遍，不过夜',
        rrule: 'FREQ=DAILY',
      },
      {
        title: '随手录入人物新近况',
        detail: '有新喜好、家庭动态、禁忌或纪念日，10 秒随手记下',
        rrule: 'FREQ=DAILY',
      },
      {
        title: '核对交付进度与客情反馈',
        detail: '确认近期合作交付节点与重要客户的使用反馈',
        rrule: 'FREQ=DAILY',
      },
    ],
  },
  {
    key: 'advisor',
    name: '独立顾问与商务社交包',
    hint: '适合独立顾问 / 投融资 / 咨询 / 高端定制与商务社交场景',
    items: [
      {
        title: '回访 3 位近期沉默的关键人',
        detail: '结合档案近况发一句自然问候，不生硬推销',
        rrule: 'FREQ=WEEKLY;BYDAY=MO,TU,WE,TH,FR',
      },
      {
        title: '整理今日拜访与饭局记录',
        detail: '把聊天要点、引荐关系和约定顺手录入档案',
        rrule: 'FREQ=DAILY',
      },
      {
        title: '查看未来 7 天生日与重要纪念日',
        detail: '提前准备得体祝福或贴心伴手礼',
        rrule: 'FREQ=WEEKLY;BYDAY=MO',
      },
    ],
  },
] as const
