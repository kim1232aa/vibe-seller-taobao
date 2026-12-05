import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { main34Api } from '../api'
import { materialCenterApi } from '../materialCenterApi'
import type { Store } from '../types'
import { videoStudioApi } from '../videoStudioApi'
import type { VideoWritebackStatusResponse } from '../videoStudioTypes'
import { VideoStudioWorkbench } from '../views/VideoStudioWorkbench'
import { makeCatalog, makeProject } from './videoStudioFixtures'

afterEach(() => vi.restoreAllMocks())

describe('VideoStudioWorkbench Qianniu publish', () => {
  it('enforces confirmation & validation gates on publish button and surfaces HUMAN_REQUIRED & error codes', async () => {
    const store: Store = {
      id: 'store-1',
      name: '测试淘宝店',
      browser_backend: 'chrome',
      browser_config: {},
      ziniao_account_id: null,
      browser_oauth: null,
      platforms: ['taobao'],
      countries: ['CN'],
      platform_countries: { taobao: ['CN'] },
      created_at: '2026-12-03T00:00:00Z',
      updated_at: '2026-12-03T00:00:00Z',
    }
    const unconfirmed = makeProject({
      store_id: 'store-1',
      status: 'video_ready',
      video: {
        rel_path: 'stage7/merged-video.mp4',
        video_url: '/api/video-studio/projects/vs_demo123456/video/download?attachment=0',
        download_url: '/api/video-studio/projects/vs_demo123456/video/download?attachment=1',
        aspect_ratio: '3:4',
        resolution: '1080p',
        include_audio: true,
        meta: {
          duration: 3.0,
          width: 1080,
          height: 1440,
          fps: 30,
          aspect: '3:4',
          vcodec: 'h264',
          acodec: 'aac',
          has_audio: true,
          size_bytes: 512000,
        },
        input_hash: 'vid-short',
        composed_at: '2026-12-03T10:00:00Z',
      },
    })
    const confirmedValid = makeProject({
      ...unconfirmed,
      status: 'completed',
      confirmations: {
        ...unconfirmed.confirmations,
        output: {
          confirmed: true,
          confirmed_at: '2026-12-03T10:05:00Z',
          note: null,
          confirm_video: true,
          confirm_draft: false,
        },
      },
      video: {
        ...unconfirmed.video,
        meta: {
          ...unconfirmed.video.meta!,
          duration: 6.5,
        },
      },
      updated_at: '2026-12-03T10:05:00Z',
    })
    const succeededProject = makeProject({
      ...confirmedValid,
      item_id: '100000000001',
      writeback: {
        status: 'succeeded',
        step: 'done',
        store_id: 'store-1',
        item_id: '100000000001',
        video_rel_path: 'stage7/merged-video.mp4',
        muse_group_id: null,
        video_id: '900000000001',
        video_url: null,
        audit_status: '审核中',
        before_video_ids: [],
        observed_video_ids: ['900000000001'],
        readback_verified: true,
        human_required: false,
        punish_url: null,
        error_code: null,
        error_message: null,
        validation: null,
        started_at: '2026-12-03T10:06:00Z',
        completed_at: '2026-12-03T10:07:00Z',
        updated_at: '2026-12-03T10:07:00Z',
      },
      updated_at: '2026-12-03T10:07:00Z',
    })

    const statusUnconfirmed: VideoWritebackStatusResponse = {
      project: unconfirmed,
      writeback: {
        status: 'idle',
        step: '',
        store_id: 'store-1',
        item_id: null,
        video_rel_path: null,
        muse_group_id: null,
        video_id: null,
        video_url: null,
        audit_status: null,
        before_video_ids: [],
        observed_video_ids: [],
        readback_verified: false,
        human_required: false,
        punish_url: null,
        error_code: null,
        error_message: null,
        validation: null,
        started_at: null,
        completed_at: null,
        updated_at: null,
      },
      validation: {
        ok: false,
        video_rel_path: 'stage7/merged-video.mp4',
        resolved_aspect: '3:4',
        meta: unconfirmed.video.meta,
        errors: ['视频时长 3.0s 低于淘宝最低要求 5 秒'],
        warnings: [],
        checked_at: '2026-12-03T10:00:00Z',
      },
      can_publish: false,
      block_reason: '必须先人工确认最终成片与草稿，才允许发布到千牛',
      block_code: 'OUTPUT_CONFIRM_REQUIRED',
      edit_url: null,
      challenge_action_url: null,
    }
    const statusReady: VideoWritebackStatusResponse = {
      ...statusUnconfirmed,
      project: confirmedValid,
      validation: {
        ok: true,
        video_rel_path: 'stage7/merged-video.mp4',
        resolved_aspect: '3:4',
        meta: confirmedValid.video.meta,
        errors: [],
        warnings: [],
        checked_at: '2026-12-03T10:05:00Z',
      },
      can_publish: true,
      block_reason: null,
      block_code: null,
    }

    vi.spyOn(videoStudioApi, 'getCatalog').mockResolvedValue(makeCatalog())
    vi.spyOn(videoStudioApi, 'listProjects').mockResolvedValue([unconfirmed])
    vi.spyOn(main34Api, 'getItems').mockResolvedValue({
      store_id: 'store-1',
      supported: true,
      platforms: ['taobao'],
      last_scanned_at: null,
      counts: {
        total: 1,
        missing_3_4: 0,
        generating: 0,
        ai_reviewing: 0,
        ai_rejected: 0,
        pending_human_review: 0,
        human_rejected: 0,
        pending_writeback: 0,
        pending_publish: 0,
        readback_failed: 0,
        done: 1,
        skipped: 0,
      },
      total: 1,
      items: [
        {
          id: 'row-1',
          store_id: 'store-1',
          item_id: '100000000001',
          title: '香薰蜡烛测试品',
          shelf_status: 'on_sale',
          source_images: [],
          current_3_4_images: [],
          status: 'done',
          auto_retry_count: 0,
          max_auto_retries: 2,
          last_error: null,
          last_scanned_at: null,
          latest_candidate: null,
          latest_writeback: null,
          created_at: '',
          updated_at: '',
        },
      ],
    })
    vi.spyOn(materialCenterApi, 'getItems').mockResolvedValue({
      items: [],
      total: 0,
      counts: {
        total: 0,
        missing_white_bg: 0,
        missing_transparent: 0,
        missing_scene: 0,
        missing_copy: 0,
        pending_human_review: 0,
        ready: 0,
        done: 0,
      },
    })
    const statusSpy = vi
      .spyOn(videoStudioApi, 'getWritebackStatus')
      .mockResolvedValueOnce(statusUnconfirmed)
      .mockResolvedValue(statusReady)
    const confirmOutSpy = vi
      .spyOn(videoStudioApi, 'confirmOutput')
      .mockResolvedValue(confirmedValid)
    const openChallengeSpy = vi
      .spyOn(main34Api, 'openChallenge')
      .mockResolvedValue({ opened: true, url: 'https://example.com/punish' })
    const publishSpy = vi
      .spyOn(videoStudioApi, 'publishToQianniu')
      .mockRejectedValueOnce(
        Object.assign(new Error('Request failed (409)'), {
          detail: {
            code: 'HUMAN_REQUIRED',
            message: '千牛触发安全验证（滑块/验证码），需要人工完成验证后重试。',
            human_required: true,
            punish_url: 'https://example.com/punish',
            challenge_action_url: '/api/stores/store-1/captcha/solve?mode=manual',
          },
          status: 409,
        }),
      )
      .mockRejectedValueOnce(
        Object.assign(new Error('Request failed (502)'), {
          detail: {
            code: 'READBACK_MISMATCH',
            message: '已提交千牛但重载回读未检测到新绑定视频',
          },
          status: 502,
        }),
      )
      .mockResolvedValueOnce({
        ...statusReady,
        project: succeededProject,
        writeback: succeededProject.writeback!,
      })

    render(<VideoStudioWorkbench store={store} />)

    // 1. Before output confirmation & valid video specs: button stays disabled and gate hints render
    await screen.findByTestId('vs-qianniu-publish-panel')
    await waitFor(() => expect(statusSpy).toHaveBeenCalled())
    expect(screen.getByTestId('vs-publish-confirm-gate-hint')).toBeInTheDocument()
    expect(screen.getByTestId('vs-publish-validation-badge')).toHaveTextContent(
      '成片未通过校验',
    )
    expect(screen.getByTestId('vs-publish-qianniu-btn')).toBeDisabled()

    // Select product from dropdown
    const itemSelect = await screen.findByTestId('vs-publish-item-select')
    await waitFor(() =>
      expect(itemSelect).toHaveTextContent('香薰蜡烛测试品 (100000000001)'),
    )
    fireEvent.change(itemSelect, { target: { value: '100000000001' } })
    expect(screen.getByTestId('vs-publish-item-id-input')).toHaveValue('100000000001')

    // Still disabled before confirmation even with item selected
    expect(screen.getByTestId('vs-publish-qianniu-btn')).toBeDisabled()

    // 2. Confirm output & become valid -> button enables
    fireEvent.click(screen.getByTestId('vs-confirm-output-btn'))
    await waitFor(() => expect(confirmOutSpy).toHaveBeenCalled())
    await waitFor(() =>
      expect(screen.getByTestId('vs-publish-qianniu-btn')).toBeEnabled(),
    )

    // 3. Risk control HUMAN_REQUIRED -> explicit human verification prompt & jump controls
    fireEvent.click(screen.getByTestId('vs-publish-qianniu-btn'))
    const humanBanner = await screen.findByTestId('vs-publish-human-required')
    expect(humanBanner).toHaveTextContent('需要人工完成验证')
    expect(humanBanner).toHaveTextContent('HUMAN_REQUIRED')
    expect(screen.getByTestId('vs-publish-jump-link')).toHaveAttribute(
      'href',
      'https://example.com/punish',
    )
    fireEvent.click(screen.getByTestId('vs-publish-open-challenge-btn'))
    await waitFor(() => expect(openChallengeSpy).toHaveBeenCalledWith('store-1'))

    // 4. Readback mismatch error -> surfaces real error code READBACK_MISMATCH
    fireEvent.click(screen.getByTestId('vs-publish-qianniu-btn'))
    const errBanner = await screen.findByTestId('vs-publish-error')
    expect(errBanner).toHaveTextContent('READBACK_MISMATCH')
    expect(errBanner).toHaveTextContent('已提交千牛但重载回读未检测到新绑定视频')

    // 5. Retry succeeds -> displays item_id & video_id readback confirmation
    fireEvent.click(screen.getByTestId('vs-publish-qianniu-btn'))
    await waitFor(() => expect(publishSpy).toHaveBeenCalledTimes(3))
    const okBanner = await screen.findByTestId('vs-publish-result')
    expect(okBanner).toHaveTextContent('100000000001')
    expect(okBanner).toHaveTextContent('900000000001')
  })
})
