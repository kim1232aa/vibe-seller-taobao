import { useCallback, useEffect } from 'react'
import { api, main34Api } from '../../api'
import type { ScanJobOut, Store } from '../../types'
import { canResumeScanJob, isScanJobActive, scanJobOutcomeNotice } from './scanJobHelpers'
import { manualGateKind } from './statusConfig'
import { isScanSseConnected, watchScanProgress } from './scanLiveProgress'
import type { TFunction } from 'i18next'
import type { MainWorkbenchState } from './useMainWorkbenchState'

// Manual captcha clearing: the human drags the slider in the opened
// challenge page, so the workbench can only watch for the result.
const CAPTCHA_POLL_INTERVAL_MS = 3000
const CAPTCHA_POLL_MAX_ATTEMPTS = 40
const sleep = (ms: number) => new Promise<void>(resolve => setTimeout(resolve, ms))

export function useWorkbenchScanning(store: Store, state: MainWorkbenchState, loadData: () => Promise<void>, t: TFunction) {
  const {
    lastScanJobsSupported, scanning, setScanning, setActiveScanJob, setResumableScanJob,
    cancellingScan, setCancellingScan, setBannerNotice, setCaptchaBusy, openingBrowser,
    setOpeningBrowser, mountedRef, activeStoreIdRef, activeScanJobRef, scanWatchRef,
    scanResumedStoreIdRef, captchaRunTokenRef,
  } = state

  const runScanPolling = useCallback(async (
    targetStoreId: string,
    initialJob: ScanJobOut,
    opts?: { waitForUpdate?: boolean },
  ) => {
    scanWatchRef.current?.abort()
    const ctrl = new AbortController()
    scanWatchRef.current = ctrl
    const watcher = watchScanProgress(initialJob.job_id, ctrl.signal)
    const isCurrent = () =>
      mountedRef.current &&
      activeStoreIdRef.current === targetStoreId &&
      !ctrl.signal.aborted

    setScanning(true)
    setActiveScanJob(initialJob)
    activeScanJobRef.current = initialJob
    setResumableScanJob(null)

    let waitNext = opts?.waitForUpdate ?? true
    let lastPersisted = initialJob.persisted_count
    let lastCompletedPage = initialJob.last_completed_page
    let consecutivePollErrors = 0

    try {
      while (isCurrent()) {
        if (waitNext) {
          await watcher.wait()
        }
        waitNext = true
        if (!isCurrent()) return
        let job: ScanJobOut
        try {
          job = await main34Api.getScanJob(targetStoreId, initialJob.job_id)
          consecutivePollErrors = 0
        } catch (err) {
          if (!isCurrent()) return
          consecutivePollErrors += 1
          if (consecutivePollErrors < 4) {
            await sleep(1500)
            continue
          }
          throw err
        }
        if (!isCurrent()) return
        setActiveScanJob(job)
        activeScanJobRef.current = job
        const progressed =
          job.persisted_count !== lastPersisted ||
          job.last_completed_page !== lastCompletedPage
        if (progressed) {
          lastPersisted = job.persisted_count
          lastCompletedPage = job.last_completed_page
          void loadData()
        }
        if (isScanJobActive(job)) continue

        setActiveScanJob(null)
        activeScanJobRef.current = null
        setScanning(false)
        setResumableScanJob(canResumeScanJob(job) ? job : null)
        const notice = scanJobOutcomeNotice(job, t)
        if (notice) setBannerNotice(notice)
        await loadData()
        return
      }
    } catch (err: unknown) {
      if (isCurrent()) {
        const msg = err instanceof Error ? err.message : String(err)
        setBannerNotice({
          type: 'error',
          text: t('mainImageWorkbench.scanJob.pollFailed', {
            detail: msg,
            defaultValue: `盘点状态查询暂时中断：${msg}。已保存的商品已保留，可稍后刷新页面或点击「继续盘点」。`,
          }),
        })
        await loadData()
      }
    } finally {
      watcher.stop()
      if (isCurrent()) {
        setActiveScanJob(null)
        activeScanJobRef.current = null
        setScanning(false)
      }
    }
  }, [activeScanJobRef, activeStoreIdRef, loadData, mountedRef, scanWatchRef, setActiveScanJob, setBannerNotice, setResumableScanJob, setScanning, t])

  useEffect(() => {
    if (!lastScanJobsSupported || scanResumedStoreIdRef.current === store.id) return
    scanResumedStoreIdRef.current = store.id
    const targetStoreId = store.id
    void main34Api.getLatestScanJob(targetStoreId)
      .then(latest => {
        if (
          !mountedRef.current ||
          activeStoreIdRef.current !== targetStoreId ||
          !latest ||
          activeScanJobRef.current !== null
        ) {
          return
        }
        if (isScanJobActive(latest)) {
          void runScanPolling(targetStoreId, latest, { waitForUpdate: !isScanSseConnected() })
        } else if (canResumeScanJob(latest)) {
          setResumableScanJob(latest)
        }
      })
      .catch(() => null)
  }, [lastScanJobsSupported, store.id, runScanPolling, scanResumedStoreIdRef, mountedRef, activeStoreIdRef, activeScanJobRef, setResumableScanJob])

  const startScanJob = async (resume: boolean) => {
    if (scanning || activeScanJobRef.current !== null) return
    const targetStoreId = store.id
    if (lastScanJobsSupported) {
      try {
        setScanning(true)
        setBannerNotice(null)
        const job = await main34Api.createScanJob(targetStoreId, {
          mode: 'auto',
          resume,
        })
        if (!mountedRef.current || activeStoreIdRef.current !== targetStoreId) return
        setResumableScanJob(null)
        if (isScanJobActive(job)) {
          await runScanPolling(targetStoreId, job, { waitForUpdate: true })
        } else {
          setScanning(false)
          setResumableScanJob(canResumeScanJob(job) ? job : null)
          const notice = scanJobOutcomeNotice(job, t)
          if (notice) setBannerNotice(notice)
          await loadData()
        }
      } catch (err: unknown) {
        console.error('Failed to start scan job:', err)
        if (mountedRef.current && activeStoreIdRef.current === targetStoreId) {
          const msg = err instanceof Error ? err.message : String(err)
          setBannerNotice({ type: 'error', text: msg })
          setScanning(false)
          await loadData()
        }
      }
      return
    }
    try {
      setScanning(true)
      setBannerNotice(null)
      const res = await main34Api.scan(targetStoreId, [], {
        mode: 'auto',
        ...(resume ? { resume: true } : {}),
      })
      if (!mountedRef.current || activeStoreIdRef.current !== targetStoreId) return
      if (res && res.gate_resolution === 'human_required') {
        setBannerNotice({
          type: 'info',
          text: res.detail || t('mainImageWorkbench.honest.humanRequiredDesc', '千牛后台需要滑块验证或人工确认，系统已为您准备好合规图片：'),
        })
      } else if (res && res.detail) {
        setBannerNotice({
          type: res.ok ? 'info' : 'error',
          text: res.detail,
        })
      }
      await loadData()
    } catch (err: unknown) {
      console.error('Failed to scan store images:', err)
      if (mountedRef.current && activeStoreIdRef.current === targetStoreId) {
        const msg = err instanceof Error ? err.message : String(err)
        setBannerNotice({ type: 'error', text: msg })
        await loadData()
      }
    } finally {
      if (mountedRef.current && activeStoreIdRef.current === targetStoreId) {
        setScanning(false)
      }
    }
  }

  const openStoreBrowser = async (
    targetStoreId: string,
    options?: { preserveBanner?: boolean },
  ) => {
    if (openingBrowser) return
    const preserveBanner = options?.preserveBanner ?? false
    setOpeningBrowser(true)
    if (!preserveBanner) {
      setBannerNotice(null)
    }
    try {
      await api.post(`/api/stores/${targetStoreId}/browser/start?open_home=1`)
      if (!mountedRef.current || activeStoreIdRef.current !== targetStoreId) return
      if (!preserveBanner) {
        setBannerNotice({
          type: 'info',
          text: t('taobaoQuick.browserStarted', '已启动该店铺浏览器，如未登录请在弹出的窗口中扫码或登录千牛。'),
        })
      }
    } catch (err: unknown) {
      if (!mountedRef.current || activeStoreIdRef.current !== targetStoreId) return
      if (!preserveBanner) {
        setBannerNotice({
          type: 'error',
          text: err instanceof Error ? err.message : t('taobaoQuick.browserStartFailed', '启动店铺浏览器失败'),
        })
      }
    } finally {
      if (mountedRef.current && activeStoreIdRef.current === targetStoreId) {
        setOpeningBrowser(false)
      }
    }
  }

  const handleOpenBrowser = () => openStoreBrowser(store.id)

  const handleScan = () => startScanJob(false)
  const handleResumeScan = () => startScanJob(true)

  const handleCancelScan = async () => {
    const currentJob = activeScanJobRef.current
    if (!currentJob || cancellingScan) return
    const targetStoreId = store.id
    setCancellingScan(true)
    try {
      const cancelled = await main34Api.cancelScanJob(targetStoreId, currentJob.job_id)
      if (!mountedRef.current || activeStoreIdRef.current !== targetStoreId) return
      scanWatchRef.current?.abort()
      setActiveScanJob(null)
      activeScanJobRef.current = null
      setScanning(false)
      setResumableScanJob(canResumeScanJob(cancelled) ? cancelled : null)
      const notice = scanJobOutcomeNotice(cancelled, t)
      if (notice) setBannerNotice(notice)
      await loadData()
    } catch (err: unknown) {
      if (mountedRef.current && activeStoreIdRef.current === targetStoreId) {
        setBannerNotice({ type: 'error', text: err instanceof Error ? err.message : String(err) })
      }
    } finally {
      if (mountedRef.current && activeStoreIdRef.current === targetStoreId) {
        setCancellingScan(false)
      }
    }
  }

  const openBrowserForChallenge = async (
    targetStoreId: string,
    gateCode?: string | null,
    options?: { openedBannerPrefix?: string },
  ) => {
    if (!mountedRef.current || activeStoreIdRef.current !== targetStoreId) return { opened: false }
    const kind = manualGateKind(gateCode)
    if (kind === 'login') {
      await openStoreBrowser(targetStoreId, { preserveBanner: Boolean(options) })
      return { opened: false }
    }
    if (kind !== 'verification') return { opened: false }
    return solveCaptchaNow({
      storeId: targetStoreId,
      autoFallbackToOpenBrowser: true,
      preserveBannerOnFallback: true,
      openedBannerPrefix: options?.openedBannerPrefix,
    })
  }

  const pollChallengeUntilCleared = async (targetStoreId: string, token: number) => {
    const cancelled = () =>
      !mountedRef.current ||
      activeStoreIdRef.current !== targetStoreId ||
      captchaRunTokenRef.current !== token

    try {
      for (let attempt = 0; attempt < CAPTCHA_POLL_MAX_ATTEMPTS; attempt++) {
        await sleep(CAPTCHA_POLL_INTERVAL_MS)
        if (cancelled()) return

        const status = await main34Api.challengeStatus(targetStoreId)
        if (cancelled()) return

        if (status?.cleared) {
          setBannerNotice({
            type: 'success',
            text: t('mainImageWorkbench.captchaCleared', '验证已通过，可以重试上传'),
          })
          return
        }
      }

      if (cancelled()) return
      setBannerNotice({
        type: 'info',
        text: t('mainImageWorkbench.captchaTimeout', '还没检测到通过，可以再点一次'),
      })
    } catch (e) {
      if (cancelled()) return
      setBannerNotice({
        type: 'error',
        text: (e as Error)?.message || t('mainImageWorkbench.captchaFailed', '过验证失败'),
      })
    } finally {
      if (!cancelled()) setCaptchaBusy(false)
    }
  }

  const solveCaptchaNow = async (options?: {
    storeId?: string
    autoFallbackToOpenBrowser?: boolean
    preserveBannerOnFallback?: boolean
    openedBannerPrefix?: string
  }): Promise<{ opened: boolean }> => {
    // Token identity, not a boolean: a stale loop from an earlier click
    // (or the previous store) must not be revived by a new run resetting
    // a shared flag.
    const targetStoreId = options?.storeId ?? store.id
    const autoFallbackToOpenBrowser = options?.autoFallbackToOpenBrowser ?? false
    const preserveBannerOnFallback = options?.preserveBannerOnFallback ?? false
    const token = ++captchaRunTokenRef.current
    const cancelled = () =>
      !mountedRef.current ||
      activeStoreIdRef.current !== targetStoreId ||
      captchaRunTokenRef.current !== token

    setCaptchaBusy(true)
    try {
      const opened = await main34Api.openChallenge(targetStoreId)
      if (cancelled()) return { opened: false }
      if (!opened?.opened) {
        setCaptchaBusy(false)
        if (autoFallbackToOpenBrowser) {
          await openStoreBrowser(targetStoreId, { preserveBanner: preserveBannerOnFallback })
        } else if (!preserveBannerOnFallback) {
          setBannerNotice({
            type: 'info',
            text: opened?.reason || t('mainImageWorkbench.captchaNone', '当前页面没有验证挑战'),
          })
        }
        return { opened: false }
      }

      const hint = t(
        'mainImageWorkbench.captchaManualHint',
        '已打开验证页，请在浏览器里拖动滑块，我会自动检测结果',
      )
      setBannerNotice({
        type: 'info',
        text: options?.openedBannerPrefix ? `${options.openedBannerPrefix} · ${hint}` : hint,
      })

      void pollChallengeUntilCleared(targetStoreId, token)
      return { opened: true }
    } catch (e) {
      if (cancelled()) return { opened: false }
      setCaptchaBusy(false)
      if (autoFallbackToOpenBrowser) {
        await openStoreBrowser(targetStoreId, { preserveBanner: preserveBannerOnFallback })
      } else if (!preserveBannerOnFallback) {
        setBannerNotice({
          type: 'error',
          text: (e as Error)?.message || t('mainImageWorkbench.captchaFailed', '过验证失败'),
        })
      }
      return { opened: false }
    }
  }

  return { handleOpenBrowser, handleScan, handleResumeScan, handleCancelScan, solveCaptchaNow, openBrowserForChallenge }
}
