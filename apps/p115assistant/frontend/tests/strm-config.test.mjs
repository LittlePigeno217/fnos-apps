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
