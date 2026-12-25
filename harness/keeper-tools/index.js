/**
 * Keeper 工具插件：把主服务的只读/复合接口 + 4 种写动作暴露给 Harness 的模型，
 * 同时桥接 `agent/assistant-stream` 逐 token 增量流与 `SIGUSR2` 优雅取消。
 *
 * 设计依据（`docs/ARCHITECTURE.md` 19.7 / 19.7.10 / 19.7.12，2026-11-06 校正）：
 *  · 业务真相只在 Postgres。读工具每次都真的去问主服务，不缓存、不落副本，
 *    模型不许把"王姐喜欢普洱"记进自己的 memory（19.7.5）
 *  · 写动作只有 4 种白名单（建待办 / 建事件 / 记事实 / 记往来），
 *    `add_fact` v1.1.0 起直写 confirmed 并支持一键撤销
 *  · 一轮最多 3 个写动作，由主服务 `services/turn_budget.py` 按活跃轮计数
 *  · 侧车挂了不影响主流程：这里抛错只让这一轮降级为内置对话
 *
 * 配置由主服务孵化 `dsh --profile sdk-minimal` 常驻子进程时注入 env，
 * **不再有 `harness/.env` 或静态 token 粘贴**（docs/40 H1）：
 *  · KEEPER_API              主服务地址，默认 http://127.0.0.1:8000
 *  · KEEPER_ASSISTANT_TOKEN  用户级签名令牌（v1.<uid>.<exp>.<sig>），绑定当前用户
 */

import { defineTool } from '@deepseek-ai/dsh-tools'

const API = (process.env.KEEPER_API || 'http://127.0.0.1:8000').replace(/\/$/, '')
const TOKEN = process.env.KEEPER_ASSISTANT_TOKEN || ''

export const name = 'keeper-tools'
export const inject = ['tools']

/**
 * 调一次只读接口。
 * 主服务统一返回 {data, meta?}，这里把 data 剥出来给模型 —— 外层信封对它没意义。
 */
async function get(path, query) {
  if (!TOKEN) {
    throw new Error('KEEPER_ASSISTANT_TOKEN 没配，助理接口调不通')
  }
  const url = new URL(API + path)
  Object.entries(query || {}).forEach(([key, value]) => {
    if (Array.isArray(value)) {
      value.forEach((item) => {
        if (item !== undefined && item !== null && item !== '') {
          url.searchParams.append(key, String(item))
        }
      })
    } else if (value !== undefined && value !== null && value !== '') {
      url.searchParams.set(key, String(value))
    }
  })

  const response = await fetch(url, {
    headers: { 'X-Assistant-Token': TOKEN, Accept: 'application/json' },
  })

  if (!response.ok) {
    // 把状态码和原因交给模型，让它能如实说"查不到"，而不是编一个
    const text = await response.text()
    throw new Error(`Keeper API ${response.status} ${path}: ${text.slice(0, 200)}`)
  }

  const payload = await response.json()
  return payload.data
}

/**
 * 写一条动作。和 get 的区别只有 method 和 body，
 * 错误处理一样：把主服务说的原因原样交给模型（它会据此反问用户）。
 */
async function post(path, body) {
  if (!TOKEN) {
    throw new Error('KEEPER_ASSISTANT_TOKEN 没配，助理接口调不通')
  }
  const response = await fetch(API + path, {
    method: 'POST',
    headers: {
      'X-Assistant-Token': TOKEN,
      'Content-Type': 'application/json',
      Accept: 'application/json',
    },
    body: JSON.stringify(body),
  })
  if (!response.ok) {
    const text = await response.text()
    throw new Error(`Keeper API ${response.status} ${path}: ${text.slice(0, 200)}`)
  }
  return (await response.json()).data
}

/** 统一的输出投影：原样 JSON 给模型看。 */
function jsonOutput(description) {
  return {
    schema: { type: 'json', description },
    render: (_args, value) => [{ type: 'text', text: JSON.stringify(value) }],
  }
}

export function apply(ctx) {
  // v1.1.4 真流式：监听 dsh 进程内 agent/assistant-stream（必须 global: true 以接收全部动态 agent 事件），
  // 仅转发可见 text-delta（绝不透 reasoning）
  if (typeof ctx.on === 'function') {
    ctx.on(
      'agent/assistant-stream',
      ({ agent, frame }) => {
        if (!frame || frame.type !== 'chunk') return
        const chunk = frame.chunk
        if (
          !chunk ||
          chunk.type !== 'text-delta' ||
          typeof chunk.text !== 'string' ||
          !chunk.text
        ) {
          return
        }
        const sessionId = String(agent?.session?.id || '')
        if (!sessionId) return
        process.stdout.write(
          `${JSON.stringify({
            jsonrpc: '2.0',
            method: 'session.delta',
            params: { sessionId, text: chunk.text },
          })}\n`,
        )
      },
      { global: true },
    )
  }

  // v1.1.4 优雅停止生成：主服务发 SIGUSR2 取消当前运行中的 agent 轮次，保活常驻 dsh 进程
  if (process.platform !== 'win32') {
    const onCancelSignal = () => {
      const agents =
        (typeof ctx.get === 'function' ? ctx.get('agents') : null) ||
        (typeof ctx.root?.get === 'function' ? ctx.root.get('agents') : null) ||
        ctx.agents
      if (!agents || typeof agents.list !== 'function') return
      for (const agent of agents.list()) {
        if (agent?.status === 'running' && typeof agent.cancel === 'function') {
          agent.cancel({ kind: 'user' })
        }
      }
    }
    process.on('SIGUSR2', onCancelSignal)
    if (typeof ctx.on === 'function') {
      ctx.on('dispose', () => {
        process.off('SIGUSR2', onCancelSignal)
      })
    }
  }

  ctx.tools.register(
    defineTool({
      name: 'keeper_today',
      description:
        '查今天该做什么：今天要联系谁、哪条待办到期、有什么提醒。用户问"我今天该干什么""今天该联系谁"时先调它。',
      parameters: {},
      output: jsonOutput('今日任务列表'),
      async execute() {
        return await get('/api/assistant/today')
      },
    }),
  )

  ctx.tools.register(
    defineTool({
      name: 'keeper_find_person',
      description:
        '按昵称或别名找人，返回 id、阶段、标签。用户只说了个名字、但你需要 person_id 时先调它。不传关键词就是最近更新的人。',
      parameters: {
        keyword: { type: 'string', description: '昵称或别名的一部分，比如"王姐"' },
        limit: { type: 'integer', description: '最多返回几个，默认 20' },
      },
      output: jsonOutput('匹配到的人'),
      async execute(args) {
        return await get('/api/assistant/persons', {
          keyword: args.keyword,
          limit: args.limit,
        })
      },
    }),
  )

  ctx.tools.register(
    defineTool({
      name: 'keeper_person_brief',
      description:
        '【优先使用·复合简报】一次拿齐某位联系人的完整信息：基础档案（预算/生日/圈层/阶段/近期日程）、人群标签(persona_tags)、全量去重禁忌(taboos)、已确认事实、近12个月往来与互动统计、关系温度与行动建议。' +
        '需要了解某人全貌、准备选礼推品或判断是否适合打扰时，优先调用这 1 个工具替代连续调用 keeper_person + keeper_facts + keeper_ledger + keeper_temperature。',
      parameters: {
        person_id: {
          type: 'integer',
          description: '人的 id，从 keeper_find_person 拿',
          required: true,
        },
        ledger_limit: {
          type: 'integer',
          description: '可选，近 12 个月往来最多返回几笔，默认 12',
        },
        fact_limit: {
          type: 'integer',
          description: '可选，已确认事实最多返回几条，默认 30',
        },
      },
      output: jsonOutput('联系人完整档案简报（含禁忌、人群标签、近12月往来与关系温度）'),
      async execute(args) {
        return await get(`/api/assistant/persons/${args.person_id}/brief`, {
          ledger_limit: args.ledger_limit,
          fact_limit: args.fact_limit,
        })
      },
    }),
  )

  ctx.tools.register(
    defineTool({
      name: 'keeper_person',
      description:
        '看一个人的档案：阶段、关系角色、生日、禁忌、标签、往来收支合计、各类条目数量。回答"这个人什么情况"之前先调它。',
      parameters: {
        person_id: {
          type: 'integer',
          description: '人的 id，从 keeper_find_person 拿',
          required: true,
        },
      },
      output: jsonOutput('档案'),
      async execute(args) {
        return await get(`/api/assistant/persons/${args.person_id}`)
      },
    }),
  )

  ctx.tools.register(
    defineTool({
      name: 'keeper_facts',
      description:
        '看一个人所有已确认的事实（喜好、忌讳、家庭、处境），带权重和出处。回答"她喜欢什么""有什么要注意的"必须调它，不许凭记忆答。',
      parameters: {
        person_id: { type: 'integer', description: '人的 id', required: true },
      },
      output: jsonOutput('已确认的事实'),
      async execute(args) {
        return await get(`/api/assistant/persons/${args.person_id}/facts`)
      },
    }),
  )

  ctx.tools.register(
    defineTool({
      name: 'keeper_ledger',
      description:
        '看跟一个人的往来账：收了多少、给了多少、还有几笔没结清、最近几笔明细。回答"我跟他还有账吗""上次给过什么"时用。',
      parameters: {
        person_id: { type: 'integer', description: '人的 id', required: true },
        limit: { type: 'integer', description: '返回最近几笔，默认 10' },
      },
      output: jsonOutput('往来汇总'),
      async execute(args) {
        return await get('/api/assistant/ledger', {
          person_id: args.person_id,
          limit: args.limit,
        })
      },
    }),
  )

  ctx.tools.register(
    defineTool({
      name: 'keeper_search',
      description:
        '按语义在历史材料、已确认事实与自有在售产品里统一检索：以前聊过什么、谁说过某句话、店里有什么合适商品。' +
        '传 include_products=true（或在 source_types 含 "product"）可联合召回在售/限定产品；' +
        '若同时传 person_id，产品路会自动过禁忌/预算/近一年防重四道硬闸门。' +
        '返回里的 semantic=false 表示这次是关键词匹配，没搜到不代表没记过。',
      parameters: {
        q: { type: 'string', description: '要查的事或场景，用自然语言，比如"预算紧""中秋茶礼"', required: true },
        limit: { type: 'integer', description: '返回几段，默认 5' },
        person_id: { type: 'integer', description: '可选，限定某位联系人（联查产品时自动过该人四道硬闸门）' },
        source_types: { type: 'array', items: { type: 'string' }, description: '可选，fact/raw_input/summary/product' },
        layers: { type: 'array', items: { type: 'string' }, description: '可选，meta/behavior/attitude' },
        categories: { type: 'array', items: { type: 'string' }, description: '可选，preference/taboo/structure/situation/mood/permanent' },
        exclude_categories: { type: 'array', items: { type: 'string' }, description: '可选，排除指定事实类别' },
        include_products: { type: 'boolean', description: '可选，是否同时联合检索自有在售/限定产品（默认 false）' },
      },
      output: jsonOutput('检索到的原文片段与产品'),
      async execute(args) {
        return await get('/api/assistant/search', {
          q: args.q,
          limit: args.limit,
          person_id: args.person_id,
          source_types: args.source_types,
          layers: args.layers,
          categories: args.categories,
          exclude_categories: args.exclude_categories,
          include_products: args.include_products,
        })
      },
    }),
  )

  ctx.tools.register(
    defineTool({
      name: 'keeper_products',
      description:
        '查店里当前在售或季节限定的自有产品（已下架和待确认不会返回）。问"店里有哪些无糖甜点""适合下午茶的产品有哪些"时调它。',
      parameters: {
        q: { type: 'string', description: '可选，按品名、卖点或标签关键词筛选' },
        category: { type: 'string', description: '可选，按商品分类筛选' },
        limit: { type: 'integer', description: '最多返回几件，默认 20' },
      },
      output: jsonOutput('在售自有产品列表与 active_count'),
      async execute(args) {
        return await get('/api/assistant/products', {
          q: args.q,
          category: args.category,
          limit: args.limit,
        })
      },
    }),
  )

  ctx.tools.register(
    defineTool({
      name: 'keeper_recommendations',
      description:
        '查某位联系人的推品与礼赠软建议（带价格、限定标识与真实事实依据，已过状态/禁忌/预算1.5x/近一年防重四道硬闸门）。' +
        '问"中秋/乔迁/生日适合给 TA 推什么产品"时，传 q（当下场景）或 realtime=true 走统一 RAG 实时推品；' +
        '无场景词且缓存为空时可传 refresh=true 或 realtime=true。',
      parameters: {
        person_id: { type: 'integer', description: '人的 id', required: true },
        q: { type: 'string', description: '可选，当下场景或需求词（如"中秋茶礼""控糖早餐"），传入即走实时统一 RAG 推品' },
        realtime: { type: 'boolean', description: '为 true 时强制走统一 RAG 实时匹配自有产品（默认 false）' },
        refresh: { type: 'boolean', description: '为 true 时按需重算持久化软建议（默认 false）' },
      },
      output: jsonOutput('单客推品/礼赠软建议'),
      async execute(args) {
        return await get(`/api/assistant/persons/${args.person_id}/recommendations`, {
          q: args.q,
          realtime: args.realtime,
          refresh: args.refresh,
        })
      },
    }),
  )

  ctx.tools.register(
    defineTool({
      name: 'keeper_temperature',
      description:
        '查某位联系人的关系温度分（0-100）、近期趋势、五维分解与 2×2 行动落点（该出手/别打扰/正常维护/去关心一句）。' +
        '问"跟谁最近疏远了""关系温度怎么样""现在适不适合推销/打扰"时调它；冷启动或泛客池会返回 insufficient=true。',
      parameters: {
        person_id: { type: 'integer', description: '人的 id', required: true },
      },
      output: jsonOutput('关系温度与 2×2 落点'),
      async execute(args) {
        return await get(`/api/assistant/persons/${args.person_id}/temperature`)
      },
    }),
  )

  ctx.tools.register(
    defineTool({
      name: 'keeper_general_knowledge',
      description:
        '【通用知识库，无需绑定联系人】检索送礼礼仪、茶酒知识（白茶/乌龙/普洱/绿红茶/白酒红酒）、' +
        '节令往来讲究（中秋/春节/端午）、商务沟通分寸（委婉催款/售后道歉/降温关怀）与送礼避雷常识' +
        '（控糖/过敏/养猫家庭/孕期）。与私域客户档案工具严格分开：纯常识/礼仪咨询直接调它即可。',
      parameters: {
        q: { type: 'string', description: '要咨询的礼仪、茶酒、节令或沟通问题，例如"白茶怎么泡""中秋送长辈注意什么"', required: true },
        category: {
          type: 'string',
          description: '可选分类：etiquette（送礼礼仪）/ tea_wine（茶酒知识）/ festival（节令往来）/ business_comm（商务沟通）/ taboo_care（避雷常识）',
        },
        limit: { type: 'integer', description: '返回几条，默认 5，最大 10' },
      },
      output: jsonOutput('通用礼仪与常识知识条目'),
      async execute(args) {
        return await get('/api/assistant/knowledge', {
          q: args.q,
          category: args.category,
          limit: args.limit,
        })
      },
    }),
  )

  ctx.tools.register(
    defineTool({
      name: 'keeper_create_todo',
      description:
        '建一条待办。用户说"提醒我""记一下要做什么""11 月 4 号要准备礼物"时用。' +
        '给了人名就必须填 person（昵称），系统会去认；认不出会返回 ok=false，' +
        '这时要反问用户是谁，**不要换个名字硬建**。日期用 YYYY-MM-DD。',
      parameters: {
        title: { type: 'string', description: '待办内容，一句话，不超过 100 字', required: true },
        person: { type: 'string', description: '跟谁有关，填昵称，比如"王姐"' },
        due_on: { type: 'string', description: '截止日期 YYYY-MM-DD，没有就不填' },
      },
      output: jsonOutput('创建结果'),
      async execute(args) {
        return await post('/api/assistant/actions', {
          type: 'create_todo',
          title: args.title,
          person: args.person,
          due_on: args.due_on,
        })
      },
    }),
  )

  ctx.tools.register(
    defineTool({
      name: 'keeper_create_event',
      description:
        '记一个日子（生日 / 结款 / 节日 / 自定义）。用户说"她生日是 11 月 4 号""月底该结款了"时用。' +
        '必须能认出人（person 填昵称），认不出就反问。event_type 只能是 ' +
        'birthday / payment_due / festival / custom（后端 ALLOWED_EVENT_TYPES 白名单，' +
        '没有 anniversary，写了会被判失败）。',
      parameters: {
        person: { type: 'string', description: '这个日子属于谁，填昵称', required: true },
        event_type: {
          type: 'string',
          description: 'birthday / payment_due / festival / custom',
          required: true,
        },
        occurs_on: { type: 'string', description: '日期 YYYY-MM-DD', required: true },
        title: { type: 'string', description: '标题，不填就用默认（比如"生日"）' },
      },
      output: jsonOutput('创建结果'),
      async execute(args) {
        return await post('/api/assistant/actions', {
          type: 'create_event',
          person: args.person,
          event_type: args.event_type,
          occurs_on: args.occurs_on,
          title: args.title,
        })
      },
    }),
  )

  ctx.tools.register(
    defineTool({
      name: 'keeper_add_fact',
      description:
        '记一条关于某人的事实（喜好 / 忌讳 / 家庭 / 处境 / 情绪 / 长期身份）。用户说了新情况时用。' +
        'v1.1.0 起会直接生效写入该联系人档案（支持随时撤销），所以如实告诉用户"已帮你记下，不对可随时撤销"。' +
        'category 必须是下面 6 类之一，填错后端会返回 ok=false（不会替你改类别）。',
      parameters: {
        person: { type: 'string', description: '关于谁，填昵称', required: true },
        content: { type: 'string', description: '事实本身，一句话，别加评论', required: true },
        category: {
          type: 'string',
          description:
            'preference（喜好）/ taboo（忌讳）/ structure（家庭结构）/ situation（处境）/ ' +
            'mood（情绪）/ permanent（长期身份）',
        },
        layer: {
          type: 'string',
          description:
            '可选，信息三层：meta（身份/背景元数据）/ behavior（具体行为记录）/ attitude（观点/情绪/偏好态度）',
        },
      },
      output: jsonOutput('记录结果'),
      async execute(args) {
        return await post('/api/assistant/actions', {
          type: 'add_fact',
          person: args.person,
          content: args.content,
          category: args.category,
          layer: args.layer,
        })
      },
    }),
  )

  ctx.tools.register(
    defineTool({
      name: 'keeper_create_ledger',
      description:
        '记一笔往来（收付款 / 送礼 / 订单 / 退款）。用户说"王姐今天给了 500 定金"' +
        '"我给她转了 200 红包""这单结了 3000"时用。' +
        'direction：in=对方给我，out=我给对方；amount 必须是正数；' +
        'kind 只能是 tip（红包/小费）/ order（订单）/ gift（礼物）/ payment（结款）/ refund（退款），必填；' +
        'occurred_on 用 YYYY-MM-DD，不填算今天。必须能认出人（person 填昵称），' +
        '认不出、金额没说清或方向没说清就反问用户，不要猜、不要硬建。',
      parameters: {
        person: { type: 'string', description: '跟谁的往来，填昵称', required: true },
        direction: { type: 'string', description: 'in / out', required: true },
        amount: { type: 'number', description: '金额，正数', required: true },
        kind: {
          type: 'string',
          description: 'tip / order / gift / payment / refund',
          required: true,
        },
        occurred_on: { type: 'string', description: '发生日期 YYYY-MM-DD' },
        note: { type: 'string', description: '备注，一句话' },
      },
      output: jsonOutput('记录结果'),
      async execute(args) {
        return await post('/api/assistant/actions', {
          type: 'create_ledger',
          person: args.person,
          direction: args.direction,
          amount: args.amount,
          kind: args.kind,
          occurred_on: args.occurred_on,
          note: args.note,
        })
      },
    }),
  )
}
