/**
 * 行业日常待办场景包单一事实源：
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
    key: 'retail',
    name: '私域零售日常包',
    hint: '适合茶酒 / 美妆 / 烘焙 / 高客单私域卖家',
    items: [
      { title: '复盘今日客户跟进', detail: '看一遍今天的重点咨询、意向与成交', rrule: 'FREQ=DAILY' },
      { title: '回复未读私信', detail: '把还没回的客户微信清一遍，别过夜', rrule: 'FREQ=DAILY' },
      { title: '核对今日订单与售后', detail: '确认发货进度与老客收到货后的反馈', rrule: 'FREQ=DAILY' },
      { title: '随手投喂客户新动态', detail: '有新喜好、禁忌或纪念日，随手记下来', rrule: 'FREQ=DAILY' },
    ],
  },
  {
    key: 'livestream',
    name: '直播运营日常包',
    hint: '适合带货 / 娱乐主播与 MCN 维护重点客户',
    items: [
      { title: '下播复盘互动与成交', detail: '看一遍今天的互动量、新粉与重点成交', rrule: 'FREQ=DAILY' },
      { title: '更新哥姐动态', detail: '记录重点支持者的新近况与偏好，随手投喂', rrule: 'FREQ=DAILY' },
      { title: '回复直播间私信', detail: '及时回复私信与售后咨询，不积压', rrule: 'FREQ=DAILY' },
      { title: '准备明日主推品与话题', detail: '核对明日主推款卖点与重点客户忌口', rrule: 'FREQ=DAILY' },
    ],
  },
  {
    key: 'advisor',
    name: '独立顾问日常包',
    hint: '适合保险 / 理财 / 定制 / 线下门店主理人',
    items: [
      {
        title: '回访 3 位近期沉默老客',
        detail: '结合客户近况发一句自然问候，不硬推销',
        rrule: 'FREQ=WEEKLY;BYDAY=MO,TU,WE,TH,FR',
      },
      {
        title: '整理今日拜访与沟通记录',
        detail: '把聊天要点和约定投喂进档案',
        rrule: 'FREQ=DAILY',
      },
      {
        title: '查看未来 7 天生日与纪念日',
        detail: '提前准备祝福或贴心伴手礼',
        rrule: 'FREQ=WEEKLY;BYDAY=MO',
      },
    ],
  },
] as const
