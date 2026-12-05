import { useEffect, useState } from 'react'
import { useTranslation } from 'react-i18next'
import { api } from '../../api'
import type { Store } from '../../types'

interface TaobaoSessionStatus {
  supported: boolean
  platform?: string
  browser_running?: boolean
  external_browser?: boolean
  cookie_vault_saved?: boolean
  scheduled_slot_hhmm?: string
  timezone?: string
  last_check_at?: string | null
  last_login_at?: string | null
  last_check_error?: string | null
  last_slot_at?: string | null
}

export interface TaobaoQuickSkill {
  id: string
  category: 'ops' | 'traffic' | 'data'
  title: string
  desc: string
  prompt: string
}

const TAOBAO_QUICK_SKILLS: TaobaoQuickSkill[] = [
  {
    id: 'qianniu-store-health',
    category: 'ops',
    title: '店铺健康诊断',
    desc: '按经营核心指标体检店铺，定位流量、转化或售后短板',
    prompt: '请使用 qianniu-store-health 技能对当前店铺做一次完整的店铺健康诊断，输出异常指标与优先处理建议。',
  },
  {
    id: 'qianniu-store-daily',
    category: 'ops',
    title: '每日经营日报',
    desc: '汇总近一日成交、访客、转化与异常波动，生成日报',
    prompt: '请使用 qianniu-store-daily 技能拉取当前店铺最新经营数据，生成一份每日经营日报与待关注事项。',
  },
  {
    id: 'qianniu-store-review',
    category: 'ops',
    title: '周期经营复盘',
    desc: '对比周/月维度的推广花费、ROI 与退款，输出复盘报告',
    prompt: '请使用 qianniu-store-review 技能对当前店铺近 7 天经营、推广花费、ROI 和退款做周期复盘。',
  },
  {
    id: 'qianniu-store-traffic',
    category: 'traffic',
    title: '流量结构分析',
    desc: '拆解手淘搜索、推荐与付费渠道占比，找出增长抓手',
    prompt: '请使用 qianniu-store-traffic 技能分析当前店铺的流量来源结构与转化表现，给出流量提升方案。',
  },
  {
    id: 'qianniu-store-campaign',
    category: 'traffic',
    title: '万相台 / 推广诊断',
    desc: '诊断直通车、引力魔方与万相台计划的投产与出价效率',
    prompt: '请使用 qianniu-store-campaign 技能检查当前店铺在投推广计划的花费、点击率和 ROI，给出调优清单。',
  },
  {
    id: 'qianniu-sycm',
    category: 'data',
    title: '生意参谋数据采集',
    desc: '按已校准配方采集自家店铺的商品和流量数据，导出明细',
    prompt: '请使用 qianniu-sycm 技能采集当前店铺生意参谋核心经营与商品排行数据，并整理成表格输出。',
  },
  {
    id: 'qianniu-growth',
    category: 'ops',
    title: '单品攻坚与增长',
    desc: '定位潜力款与掉量款，制定主图、标题、价格与转化优化',
    prompt: '请使用 qianniu-growth 技能分析当前店铺重点商品的访客、加购和转化，给出单品攻坚优化方案。',
  },
  {
    id: 'qianniu-listing',
    category: 'data',
    title: '商品上架与标题优化',
    desc: '按千牛规范排查类目属性、SKU 与标题关键词并辅助上架',
    prompt: '请使用 qianniu-listing 技能检查当前店铺待优化商品的标题、必填属性与卖点，并给出可执行优化方案。',
  },
]

export interface TaobaoQuickActionsProps {
  store: Store
  onOpenMainImage: () => void
  onOpenMaterialCenter?: () => void
  onOpenBuyerShow?: () => void
  onOpenVideoStudio?: () => void
  onOpenCollect: () => void
  onStartSkillTask: (prompt?: string) => void
}

export function TaobaoQuickActions({
  store,
  onOpenMainImage,
  onOpenMaterialCenter,
  onOpenBuyerShow,
  onOpenVideoStudio,
  onOpenCollect,
  onStartSkillTask,
}: TaobaoQuickActionsProps) {
  const { t } = useTranslation()
  const [launchingBrowser, setLaunchingBrowser] = useState(false)
  const [browserMsg, setBrowserMsg] = useState<{ type: 'ok' | 'err'; text: string } | null>(null)
  const [sessionStatus, setSessionStatus] = useState<TaobaoSessionStatus | null>(null)
  const [autofilling, setAutofilling] = useState(false)
  const [autofillMsg, setAutofillMsg] = useState<{ type: 'ok' | 'warn' | 'err'; text: string } | null>(null)

  const loadSessionStatus = async (targetId: string) => {
    try {
      const res = await api.get(`/api/stores/${targetId}/taobao-session`)
      if (res && typeof res === 'object' && 'supported' in res) {
        setSessionStatus(res as TaobaoSessionStatus)
      }
    } catch {
      // Non-fatal status badge
    }
  }

  useEffect(() => {
    setSessionStatus(null)
    void loadSessionStatus(store.id)
  }, [store.id])

  const handleOpenBrowser = async () => {
    if (launchingBrowser) return
    setLaunchingBrowser(true)
    setBrowserMsg(null)
    try {
      await api.post(`/api/stores/${store.id}/browser/start?open_home=1`)
      setBrowserMsg({
        type: 'ok',
        text: t('taobaoQuick.browserStarted', '已启动该店铺浏览器，如未登录请在弹出的窗口中扫码或登录千牛。'),
      })
      void loadSessionStatus(store.id)
    } catch (err) {
      setBrowserMsg({
        type: 'err',
        text: err instanceof Error ? err.message : t('taobaoQuick.browserStartFailed', '启动店铺浏览器失败'),
      })
    } finally {
      setLaunchingBrowser(false)
    }
  }

  // dsh 移植：只在用户点这个按钮时执行一次代填；验不过如实提示，不后台重放。
  const handleAutofillLogin = async () => {
    if (autofilling) return
    setAutofilling(true)
    setAutofillMsg(null)
    try {
      const res = await api.post(`/api/stores/${store.id}/autofill-login`, {})
      const data = (res ?? {}) as {
        status?: string
        logged_in?: boolean
        needsUser?: boolean
        reason?: string
      }
      if (data.logged_in) {
        setAutofillMsg({
          type: 'ok',
          text: data.reason || t('taobaoQuick.autofillOk', '已代填并登录成功。'),
        })
        void loadSessionStatus(store.id)
      } else if (data.needsUser) {
        setAutofillMsg({
          type: 'warn',
          text: t('taobaoQuick.autofillNeedsUser', '需人工接管：') + (data.reason || t('taobaoQuick.autofillNeedsUserFallback', '请在弹出的浏览器窗口里完成剩余登录步骤（滑块/短信/扫码）。')),
        })
      } else {
        setAutofillMsg({
          type: 'err',
          text: t('taobaoQuick.autofillFailed', '代填未完成') + (data.reason ? `：${data.reason}` : ''),
        })
      }
    } catch (err) {
      const e = err as Error & { detail?: unknown; status?: number }
      let text = e.message || t('taobaoQuick.autofillFailed', '代填未完成')
      if (e.status === 409 && typeof e.detail === 'string') {
        text = e.detail
      } else if (e.status === 409) {
        text = t('taobaoQuick.autofillBusy', '该店铺已在代填中，请稍后再试')
      } else if (e.status === 400) {
        text = t('taobaoQuick.autofillUnsupported', '该店铺没有淘宝/天猫/1688 卖家平台，无法代填')
      } else if (e.detail && typeof e.detail === 'object') {
        const d = e.detail as { reason?: string; message?: string }
        text = d.reason || d.message || text
      }
      setAutofillMsg({ type: 'err', text })
    } finally {
      setAutofilling(false)
    }
  }

  return (
    <div className="h-full overflow-y-auto p-6" data-testid="taobao-quick-hub">
      <div className="max-w-4xl mx-auto space-y-6">
        <div className="bg-white rounded-xl border border-gray-200 p-5 shadow-sm">
          <div className="flex flex-wrap items-center justify-between gap-3">
            <div>
              <h2 className="text-base font-semibold text-gray-900">
                {t('taobaoQuick.hubTitle', {
                  store: store.name,
                  defaultValue: `${store.name} · 淘宝/千牛快捷工作台`,
                })}
              </h2>
              <p className="text-xs text-gray-500 mt-0.5">
                {t('taobaoQuick.hubSubtitle', '常用工具与已移植的运营专家技能集中入口，点击即可启动或预填任务。')}
              </p>
              {sessionStatus?.supported && (
                <div className="flex flex-wrap items-center gap-2 mt-2 text-[11px]" data-testid="taobao-session-strip">
                  <span className={`px-2 py-0.5 rounded-full font-medium ${
                    sessionStatus.browser_running
                      ? 'bg-emerald-50 text-emerald-700 border border-emerald-200'
                      : 'bg-gray-100 text-gray-600 border border-gray-200'
                  }`}>
                    {sessionStatus.browser_running ? '店铺浏览器运行中' : '店铺浏览器未启动'}
                  </span>
                  <span className={`px-2 py-0.5 rounded-full font-medium ${
                    sessionStatus.cookie_vault_saved
                      ? 'bg-indigo-50 text-indigo-700 border border-indigo-200'
                      : 'bg-amber-50 text-amber-700 border border-amber-200'
                  }`}>
                    {sessionStatus.cookie_vault_saved ? '已加密备份千牛凭据' : '暂无加密凭据备份'}
                  </span>
                  {sessionStatus.scheduled_slot_hhmm && (
                    <span className="px-2 py-0.5 rounded-full bg-gray-50 text-gray-600 border border-gray-200">
                      每日自动保活 {sessionStatus.scheduled_slot_hhmm} ({sessionStatus.timezone || 'Asia/Shanghai'})
                    </span>
                  )}
                  {sessionStatus.last_check_error && (
                    <span className="px-2 py-0.5 rounded-full bg-rose-50 text-rose-700 border border-rose-200">
                      上次保活异常：{sessionStatus.last_check_error}
                    </span>
                  )}
                </div>
              )}
            </div>
            <div className="flex flex-col items-end gap-2">
              <div className="flex flex-wrap items-center justify-end gap-2">
                <button
                  type="button"
                  data-testid="quick-open-browser-btn"
                  onClick={handleOpenBrowser}
                  disabled={launchingBrowser}
                  className="px-3 py-1.5 text-xs font-medium rounded-lg border border-indigo-300 bg-indigo-50 text-indigo-700 hover:bg-indigo-100 disabled:opacity-50"
                >
                  {launchingBrowser
                    ? t('taobaoQuick.launchingBrowser', '正在启动浏览器…')
                    : t('taobaoQuick.openBrowser', '打开店铺浏览器 / 登录千牛')}
                </button>
                <button
                  type="button"
                  data-testid="quick-autofill-login-btn"
                  onClick={handleAutofillLogin}
                  disabled={autofilling}
                  className="px-3 py-1.5 text-xs font-medium rounded-lg border border-emerald-300 bg-emerald-50 text-emerald-700 hover:bg-emerald-100 disabled:opacity-50"
                >
                  {autofilling
                    ? t('taobaoQuick.autofilling', '正在代填登录…')
                    : t('taobaoQuick.autofillLogin', '自动填充登录')}
                </button>
              </div>
              <p className="text-[11px] text-gray-400 max-w-[16rem] text-right">
                {t('taobaoQuick.autofillHint', '只在你点击时填一次账号密码并提交；滑块/短信仍需你在窗口里手动完成。')}
              </p>
            </div>
          </div>

          {browserMsg && (
            <div
              className={`mt-3 px-3 py-2 rounded-lg text-xs border ${
                browserMsg.type === 'ok'
                  ? 'bg-emerald-50 border-emerald-200 text-emerald-800'
                  : 'bg-rose-50 border-rose-200 text-rose-800'
              }`}
            >
              {browserMsg.text}
            </div>
          )}

          {autofillMsg && (
            <div
              className={`mt-3 px-3 py-2 rounded-lg text-xs border ${
                autofillMsg.type === 'ok'
                  ? 'bg-emerald-50 border-emerald-200 text-emerald-800'
                  : autofillMsg.type === 'warn'
                    ? 'bg-amber-50 border-amber-200 text-amber-800'
                    : 'bg-rose-50 border-rose-200 text-rose-800'
              }`}
              data-testid="autofill-login-result"
            >
              {autofillMsg.text}
            </div>
          )}

          <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-4 gap-3 mt-4">
            <button
              type="button"
              onClick={onOpenMainImage}
              className="text-left p-3.5 rounded-lg border border-gray-200 hover:border-indigo-300 hover:bg-indigo-50/40 transition-colors"
            >
              <div className="text-sm font-semibold text-gray-900">3:4 主图补齐工作台</div>
              <div className="text-xs text-gray-500 mt-1">盘点缺图商品、AI 生成与质检、人工看图并补到千牛</div>
            </button>
            {onOpenMaterialCenter && (
              <button
                type="button"
                onClick={onOpenMaterialCenter}
                className="text-left p-3.5 rounded-lg border border-gray-200 hover:border-indigo-300 hover:bg-indigo-50/40 transition-colors"
              >
                <div className="text-sm font-semibold text-gray-900">商品素材中心工作台</div>
                <div className="text-xs text-gray-500 mt-1">白底图、真透明 PNG 抠图、场景图与卖点文案生成</div>
              </button>
            )}
            {onOpenBuyerShow && (
              <button type="button" onClick={onOpenBuyerShow} className="text-left p-3.5 rounded-lg border border-gray-200 hover:border-indigo-300 hover:bg-indigo-50/40 transition-colors">
                <div className="text-sm font-semibold text-gray-900">{t('taobaoQuick.buyerShowTitle', '买家秀工作台')}</div>
                <div className="text-xs text-gray-500 mt-1">{t('taobaoQuick.buyerShowDescription', '上传参考图，生成买家秀；确认图片后可打包下载。')}</div>
              </button>
            )}
            {onOpenVideoStudio && (
              <button type="button" onClick={onOpenVideoStudio} className="text-left p-3.5 rounded-lg border border-gray-200 hover:border-indigo-300 hover:bg-indigo-50/40 transition-colors">
                <div className="text-sm font-semibold text-gray-900">{t('taobaoQuick.videoStudioTitle', '主图视频工作台')}</div>
                <div className="text-xs text-gray-500 mt-1">{t('taobaoQuick.videoStudioDescription', '从商品图制作带配音和字幕的短视频，预览后再决定是否发布。')}</div>
              </button>
            )}
            <button
              type="button"
              onClick={onOpenCollect}
              className="text-left p-3.5 rounded-lg border border-gray-200 hover:border-indigo-300 hover:bg-indigo-50/40 transition-colors"
            >
              <div className="text-sm font-semibold text-gray-900">商品采集与发布入仓</div>
              <div className="text-xs text-gray-500 mt-1">采集淘宝/天猫/1688/抖音商品，预检后直接发布或入仓</div>
            </button>
            <button
              type="button"
              onClick={() => onStartSkillTask()}
              className="text-left p-3.5 rounded-lg border border-gray-200 hover:border-indigo-300 hover:bg-indigo-50/40 transition-colors"
            >
              <div className="text-sm font-semibold text-gray-900">+ 新建自定义 AI 任务</div>
              <div className="text-xs text-gray-500 mt-1">自由输入运营指令，可自选模型服务与具体模型执行</div>
            </button>
          </div>
        </div>

        <div className="bg-white rounded-xl border border-gray-200 p-5 shadow-sm">
          <div className="flex items-center justify-between mb-3">
            <div>
              <h3 className="text-sm font-semibold text-gray-900">
                {t('taobaoQuick.skillsTitle', '千牛运营专家技能（点击一键预填任务）')}
              </h3>
              <p className="text-xs text-gray-500 mt-0.5">
                {t('taobaoQuick.skillsSubtitle', '选择运营任务后，可在弹窗里修改要求、选择模型。')}
              </p>
            </div>
          </div>

          <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-4 gap-3">
            {TAOBAO_QUICK_SKILLS.map(skill => (
              <button
                key={skill.id}
                type="button"
                data-testid={`quick-skill-${skill.id}`}
                onClick={() => onStartSkillTask(skill.prompt)}
                className="text-left p-3 rounded-lg border border-gray-200 hover:border-indigo-400 hover:bg-indigo-50/40 transition-colors flex flex-col justify-between"
              >
                <div>
                  <div className="text-xs font-semibold text-gray-900">{skill.title}</div>
                  <div className="text-[11px] text-gray-500 mt-1 leading-relaxed">{skill.desc}</div>
                </div>
                <div className="text-[11px] font-medium text-indigo-600 mt-2">发起任务 →</div>
              </button>
            ))}
          </div>
        </div>
      </div>
    </div>
  )
}
