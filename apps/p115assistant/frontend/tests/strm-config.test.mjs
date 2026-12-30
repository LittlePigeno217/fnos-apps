import test from 'node:test'
import assert from 'node:assert/strict'
import { fileURLToPath } from 'node:url'
import { createServer } from 'vite'

const root = fileURLToPath(new URL('..', import.meta.url))

test('strm config readback and save', async () => {
  const server = await createServer({
    root,
    server: { middlewareMode: true },
    appType: 'custom',
    logLevel: 'silent',
  })
  try {
    const api = (await server.ssrLoadModule('/src/api.js')).api
    const useStrm = await server.ssrLoadModule('/src/composables/useStrm.js')
    const useSettings = await server.ssrLoadModule('/src/composables/useSettings.js')

    let st = {
      base_url: 'http://10.7.0.9:3667',
      manual_base_url: '',
      relay_port: 3667,
      job: null,
    }
    api.strmStatus = async () => ({ success: true, data: st })

    await useStrm.saveStrmBase()
    assert.equal(useStrm.strmBaseUrl.value, '')

    st = {
      base_url: 'http://10.7.0.9:3667',
      manual_base_url: 'http://10.7.0.9',
      relay_port: 3667,
      job: null,
    }
    await useStrm.saveStrmBase()
    assert.equal(useStrm.strmBaseUrl.value, 'http://10.7.0.9')

    let sent = null
    api.saveConfig = async (u) => {
      sent = u
      return { success: true }
    }
    useStrm.strmBaseUrl.value = '   '
    useStrm.strmIncremental.value = true
    useStrm.strmAddSubtitles.value = false
    useSettings.settingsForm.upGenStrm = true
    useSettings.settingsForm.upDelSrc = false
    st = {
      base_url: 'http://10.7.0.9:3667',
      manual_base_url: '',
      relay_port: 3667,
      job: null,
    }

    const useStrmDelete = await server.ssrLoadModule('/src/composables/useStrmDelete.js')
    useStrmDelete.strmDelete.status = { enabled: true, auto_delete: { enabled: true } }
    const res = await useSettings.saveStrmCfg({ silent: true })
    assert.equal(res.ok, true)
    assert.deepEqual(sent, {
      strm_base_url: '',
      strm_incremental: true,
      strm_copy_sidecar: false,
      upload_generate_strm: true,
      upload_delete_source: false,
      strm_reverse_delete: true,
      strm_auto_delete: true,
    })
    assert.equal(useStrm.strmBaseUrl.value, '')
  } finally {
    await server.close()
  }
})

test('watcher errors, baseline hint and dirty count are shown', async () => {
  const server = await createServer({
    root,
    server: { middlewareMode: true },
    appType: 'custom',
    logLevel: 'silent',
  })
  try {
    const api = (await server.ssrLoadModule('/src/api.js')).api
    const useUpload = await server.ssrLoadModule('/src/composables/useUpload.js')
    const useMappings = await server.ssrLoadModule('/src/composables/useMappings.js')

    api.uploadStatus = async () => ({
      success: true,
      data: { active: 0, pending: 0, dirty: { total: 3 } },
    })
    api.uploadFailures = async () => ({ success: true, data: { count: 0, items: [] } })
    await useUpload.uploadStatus()
    assert.equal(useUpload.upload.dirty, 3)

    api.watcherStatus = async () => ({
      success: true,
      data: {
        running: true,
        risk: {},
        mapping_errors: [
          { id: 'm1', name: '坏配对', source: '/bad', error: '配对目录不可访问：目录不存在' },
        ],
        watch: {
          mappings: [
            { id: 'm1', pending: 0, last_error: '配对目录不可访问：目录不存在' },
            { id: 'm2', pending: 1, baseline_only: true, baseline_count: 5, skipped_dirs: 2, files_total: 10 },
          ],
        },
      },
    })
    await useUpload.refreshWatchStatus()
    assert.equal(useUpload.watchState.mappingErrors.length, 1)
    assert.match(useUpload.uploadWatchText.value, /1 个配对异常/)
    assert.match(useUpload.watchBaselineHint.value, /立即上传全部/)
    assert.match(useUpload.watchScanHint.value, /跳过 2 个未变化目录/)

    const bad = useMappings.mappingStatus({ id: 'm1', enabled: true, _saved: true, source: '/bad' })
    assert.equal(bad.cls, 'b-err')
    assert.match(bad.text, /异常/)
    const base = useMappings.mappingStatus({ id: 'm2', enabled: true, _saved: true, source: '/ok' })
    assert.equal(base.cls, 'b-warn')
    assert.match(base.text, /待上传存量/)
  } finally {
    await server.close()
  }
})
