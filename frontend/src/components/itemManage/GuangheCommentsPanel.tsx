import { useEffect, useId, useState } from 'react'
import { useTranslation } from 'react-i18next'
import { errorMessage } from './itemManageApi'
import { growthApi } from './growthApi'
import type { CommentsListResponse, StoreCommentItem } from './growthTypes'

export function GuangheCommentsPanel({
  storeId,
  adapterVerified,
  disabled,
}: {
  storeId: string
  adapterVerified: boolean
  disabled: boolean
}) {
  const { t } = useTranslation()
  const id = useId()
  const [data, setData] = useState<CommentsListResponse | null>(null)
  const [commentId, setCommentId] = useState('')
  const [postTitle, setPostTitle] = useState('')
  const [authorName, setAuthorName] = useState('')
  const [content, setContent] = useState('')
  const [surface, setSurface] = useState<'guanghe_comment' | 'ask_everybody' | 'trade_review'>('guanghe_comment')
  const [hasDelete, setHasDelete] = useState(false)
  const [draftEdits, setDraftEdits] = useState<Record<string, string>>({})
  const [confirmInputs, setConfirmInputs] = useState<Record<string, string>>({})
  const [notice, setNotice] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const working = busy || disabled

  const reload = async () => {
    setData(await growthApi.listComments(storeId))
  }

  useEffect(() => {
    let active = true
    void growthApi.listComments(storeId).then(res => {
      if (active) setData(res)
    }).catch(() => {})
    return () => { active = false }
  }, [storeId])

  const scan = async () => {
    setBusy(true); setError(''); setNotice('')
    try {
      const res = await growthApi.scanComments(storeId)
      setNotice(res.note || `已扫描并入队 ${res.count} 条本店评论`)
      await reload()
    } catch (e) { setError(errorMessage(e)) }
    finally { setBusy(false) }
  }

  const ingestOne = async () => {
    if (!commentId.trim() || !content.trim()) {
      setError('请填写评论 ID 与评论正文')
      return
    }
    setBusy(true); setError(''); setNotice('')
    try {
      await growthApi.ingestComments(storeId, {
        comments: [{
          comment_id: commentId.trim(),
          post_title: postTitle.trim(),
          post_store_id: storeId,
          surface,
          author_name: authorName.trim(),
          content: content.trim(),
          has_delete_action: hasDelete,
          is_author_self: hasDelete,
        }],
      })
      setCommentId(''); setContent(''); setHasDelete(false)
      await reload()
    } catch (e) { setError(errorMessage(e)) }
    finally { setBusy(false) }
  }

  const saveDraft = async (item: StoreCommentItem) => {
    const text = draftEdits[item.comment_id] ?? item.draft_reply
    setBusy(true); setError(''); setNotice('')
    try {
      await growthApi.updateCommentDraft(storeId, item.comment_id, text)
      await reload()
    } catch (e) { setError(errorMessage(e)) }
    finally { setBusy(false) }
  }

  const authorizeOne = async (item: StoreCommentItem) => {
    const text = draftEdits[item.comment_id] ?? item.draft_reply
    const confirmText = confirmInputs[item.comment_id] ?? ''
    setBusy(true); setError(''); setNotice('')
    try {
      await growthApi.authorizeCommentReply(storeId, item.comment_id, text, confirmText)
      setConfirmInputs(old => ({ ...old, [item.comment_id]: '' }))
      await reload()
    } catch (e) { setError(errorMessage(e)) }
    finally { setBusy(false) }
  }

  const submitOrReadback = async (item: StoreCommentItem, kind: 'submit' | 'readback') => {
    setBusy(true); setError(''); setNotice('')
    try {
      if (kind === 'submit') await growthApi.submitCommentReply(storeId, item.comment_id)
      else await growthApi.readbackCommentReply(storeId, item.comment_id)
      await reload()
    } catch (e) { setError(errorMessage(e)) }
    finally { setBusy(false) }
  }

  return <section className="space-y-3" aria-busy={working}>
    <p className="text-xs text-gray-600">
      {t('itemManage.growthCommentsIntro', '仅处理本店真实评论：自动跳过作者自评（带删除钮）与普通闲聊，中差评与「问大家/评价管理」判人工处理；所有回复禁留电话、微信、QQ 与外链，仅支持逐条明确授权发送，严禁批量营销群发。')}
    </p>
    {!adapterVerified && (
      <p role="status" className="rounded border border-amber-200 bg-amber-50 p-2 text-xs text-amber-900">
        {t('itemManage.growthCommentsAdapterNote', '说明：光合评论区回复提交控件尚未在真实店铺核实，完成单条授权后可复制合规话术在本店光合评论区粘贴并回读核验。')}
      </p>
    )}
    <div className="flex flex-wrap gap-2">
      <button type="button" disabled={working} onClick={() => void scan()} className="rounded border px-3 py-1.5 disabled:opacity-50">
        {t('itemManage.growthScanComments', '只读扫描本店光合评论')}
      </button>
    </div>

    <fieldset disabled={working} className="space-y-2 rounded border p-3 text-xs">
      <legend className="px-1">{t('itemManage.growthIngestComment', '导入本店真实评论记录')}</legend>
      <div className="grid gap-2 sm:grid-cols-3">
        <label htmlFor={`${id}-cid`} className="grid gap-1">评论 ID
          <input id={`${id}-cid`} value={commentId} onChange={e => setCommentId(e.target.value)} className="rounded border p-1.5 font-mono" />
        </label>
        <label htmlFor={`${id}-surface`} className="grid gap-1">来源入口
          <select id={`${id}-surface`} value={surface} onChange={e => setSurface(e.target.value as typeof surface)} className="rounded border p-1.5">
            <option value="guanghe_comment">本店逛逛/光合评论</option>
            <option value="ask_everybody">问大家（仅千牛客户端人工）</option>
            <option value="trade_review">订单评价（仅千牛客户端人工）</option>
          </select>
        </label>
        <label htmlFor={`${id}-author`} className="grid gap-1">买家昵称（脱敏）
          <input id={`${id}-author`} value={authorName} onChange={e => setAuthorName(e.target.value)} className="rounded border p-1.5" />
        </label>
      </div>
      <div className="grid gap-2 sm:grid-cols-2">
        <label htmlFor={`${id}-ptitle`} className="grid gap-1">关联帖子标题
          <input id={`${id}-ptitle`} value={postTitle} onChange={e => setPostTitle(e.target.value)} className="rounded border p-1.5" />
        </label>
        <label className="mt-5 flex items-center gap-2">
          <input type="checkbox" checked={hasDelete} onChange={e => setHasDelete(e.target.checked)} />
          带有「删除」按钮（作者自评）
        </label>
      </div>
      <label htmlFor={`${id}-content`} className="grid gap-1">评论内容
        <textarea id={`${id}-content`} rows={2} value={content} onChange={e => setContent(e.target.value)} className="rounded border p-1.5" />
      </label>
      <button type="button" disabled={working} onClick={() => void ingestOne()} className="rounded border px-3 py-1.5">
        {t('itemManage.growthAddComment', '入队并分流')}
      </button>
    </fieldset>

    {notice && <p role="status" className="text-xs text-indigo-800">{notice}</p>}

    <div className="space-y-2">
      {(data?.items ?? []).map(item => {
        const draftValue = draftEdits[item.comment_id] ?? item.draft_reply
        const confirmValue = confirmInputs[item.comment_id] ?? ''
        return (
          <div key={item.comment_id} className="space-y-2 rounded border bg-white p-3 text-xs">
            <div className="flex flex-wrap justify-between gap-2 font-medium">
              <span>{item.comment_id} · {item.post_title || '店铺逛逛帖子'} · [{item.triage}]</span>
              <span>状态：{item.state}{item.manual_only ? '（仅人工/客户端）' : ''}</span>
            </div>
            <div>评论内容：{item.content}</div>
            <div className="text-gray-600">{item.triage_reason}</div>
            {item.reply_allowed && !item.manual_only && item.state !== 'replied' && (
              <div className="space-y-2 rounded border bg-gray-50 p-2">
                {data?.templates && (
                  <div className="flex flex-wrap gap-1">
                    {Object.entries(data.templates).map(([key, tpl]) => (
                      <button key={key} type="button" disabled={working} onClick={() => setDraftEdits(old => ({ ...old, [item.comment_id]: tpl.text }))} className="rounded border bg-white px-2 py-0.5">
                        套用{tpl.label}
                      </button>
                    ))}
                  </div>
                )}
                <label htmlFor={`${id}-reply-${item.comment_id}`} className="sr-only">单条回复草稿 {item.comment_id}</label>
                <textarea id={`${id}-reply-${item.comment_id}`} rows={2} value={draftValue} onChange={e => setDraftEdits(old => ({ ...old, [item.comment_id]: e.target.value }))} disabled={working} className="w-full rounded border bg-white p-1.5" />
                <div className="flex flex-wrap gap-2">
                  <button type="button" disabled={working} onClick={() => void saveDraft(item)} className="rounded border bg-white px-2 py-1">保存草稿并检红线</button>
                </div>
                <div className="space-y-1 border-t pt-2">
                  <div>单条授权文字：<span className="font-mono font-medium">{item.confirmation}</span></div>
                  <label htmlFor={`${id}-auth-${item.comment_id}`} className="sr-only">确认单条回复 {item.comment_id}</label>
                  <input id={`${id}-auth-${item.comment_id}`} value={confirmValue} onChange={e => setConfirmInputs(old => ({ ...old, [item.comment_id]: e.target.value }))} disabled={working} placeholder={item.confirmation} className="w-full rounded border bg-white p-1.5" />
                  <div className="flex flex-wrap gap-2">
                    <button type="button" disabled={working || confirmValue !== item.confirmation || !draftValue.trim()} onClick={() => void authorizeOne(item)} className="rounded bg-rose-700 px-2 py-1 text-white disabled:opacity-50">
                      人工授权此单条回复
                    </button>
                    {item.state === 'authorized' && (
                      <button type="button" disabled={working} onClick={() => void submitOrReadback(item, 'submit')} className="rounded border bg-white px-2 py-1">
                        提交单条回复
                      </button>
                    )}
                    <button type="button" disabled={working} onClick={() => void submitOrReadback(item, 'readback')} className="rounded border bg-white px-2 py-1">
                      回读核验
                    </button>
                  </div>
                </div>
              </div>
            )}
            {item.readback && (
              <div className="text-gray-600">回读结果：{item.readback.found ? '已在评论区读回回复' : '尚未在页面读回回复'}</div>
            )}
          </div>
        )
      })}
    </div>

    {error && <p role="alert" className="text-rose-700">{error}</p>}
  </section>
}
