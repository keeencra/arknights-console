// One short-lived, read-only bridge. No account data in argv, environment, or error output.
const endpoints = new Set([
  'POST https://fp-it.portal101.cn/deviceprofile/v4',
  'POST https://as.hypergryph.com/general/v1/gen_scan/login',
  'GET https://as.hypergryph.com/general/v1/scan_status',
  'POST https://as.hypergryph.com/user/auth/v1/token_by_scan_code',
  'POST https://as.hypergryph.com/user/oauth2/v2/grant',
  'POST https://zonai.skland.com/web/v1/user/auth/generate_cred_by_code',
  'GET https://zonai.skland.com/web/v1/auth/refresh',
  'GET https://zonai.skland.com/api/v1/game/player/binding',
  'GET https://zonai.skland.com/api/v1/game/player/info',
])
const send = globalThis.fetch
let issue = 'network'
globalThis.fetch = async (input, options = {}) => {
  const url = new URL(input.url ?? input)
  const method = (options.method || input.method || 'GET').toUpperCase()
  if (url.username || url.password || url.hash || !endpoints.has(method + ' ' + url.origin + url.pathname)) throw Error()
  const response = await send(input, { ...options, redirect: 'error', signal: AbortSignal.timeout(9000) })
  if (response.status === 401) issue = 'auth'
  if (response.status === 429) issue = 'rate'
  return response
}
console.log = console.debug = console.error = console.warn = () => {}
async function main(input) {
  const sdk = await import('skland-kit')
  const api = sdk.createClient({ timeout: 9000 })
  const { hypergryph, player } = api.collections
  let session = input.session || {}
  const storage = api.storage
  for (const [key, value] of [
    [sdk.STORAGE_DID_KEY, session.did],
    [sdk.STORAGE_CREDENTIAL_KEY, session.cred],
    [sdk.STORAGE_OAUTH_TOKEN_KEY, session.token],
    [sdk.STORAGE_USER_ID_KEY, session.userId],
  ]) if (value) await storage.setItem(key, value)
  if (input.action === 'start') {
    const { scanId, scanUrl } = await hypergryph.generateScanLoginUrl()
    return { scanId, scanUrl, did: await storage.getItem(sdk.STORAGE_DID_KEY) }
  }
  if (input.action === 'poll') {
    let check
    try { check = await hypergryph.getScanStatus(input.scanId) }
    catch (error) {
      const state = { 100: 'waiting', 101: 'scanned', 102: 'expired' }[error?.cause?.status]
      if (state) return { state }
      throw error
    }
    if (!check.scanCode) {
      const text = String(check.scanStatus || '')
      return { state: /expired|过期|invalid|-1/i.test(text) ? 'expired'
        : /scanned|已扫码|confirm|^1$/i.test(text) ? 'scanned' : 'waiting' }
    }
    const token = await hypergryph.getOAuthTokenByScanCode(check.scanCode)
    const grant = await hypergryph.grantAuthorizeCode(token)
    const auth = await api.signIn(grant.code)
    if (!auth.token || !auth.cred || !auth.userId) throw Error()
    session = { token: auth.token, cred: auth.cred, userId: String(auth.userId),
      did: await storage.getItem(sdk.STORAGE_DID_KEY), refreshed: Math.floor(Date.now() / 1000) }
  } else if (input.action === 'read') {
    if (input.renew) {
      const result = await api.refresh()
      if (!result.token) throw Error()
      session = { ...session, token: result.token, refreshed: Math.floor(Date.now() / 1000) }
    }
  } else throw Error()
  const roles = (await player.getBinding()).list.filter(app => app.appCode === 'arknights')
    .flatMap(app => app.bindingList || []).filter(r => !r.isDelete)
    .map(r => ({ uid: String(r.uid), name: r.nickName, official: r.isOfficial, channel: r.channelName }))
  const records = []
  for (const target of input.targets) {
    const matches = roles.filter(r => r.uid === target.uid && r.official === (target.server === 'official')
      && (r.official ? /^(官方服?|官服|鹰角网络|鹰角)$/ : /^(b|bilibili|哔哩哔哩)(服|服务器)?$/i).test(r.channel))
    if (matches.length !== 1) continue
    const r = matches[0]
    const info = await player.getInfo({ uid: r.uid })
    const { status, chars, building, campaign, currentTs, charInfoMap, equipmentInfoMap, manufactureFormulaInfoMap } = info
    records.push({ ...r, info: { status, chars, building, campaign, currentTs, charInfoMap,
      equipmentInfoMap, manufactureFormulaInfoMap } })
  }
  return { state: 'ready', session, records }
}
try {
  let text = ''
  process.stdin.setEncoding('utf8')
  for await (const chunk of process.stdin) text += chunk
  process.stdout.write(JSON.stringify(await main(JSON.parse(text))))
} catch (error) {
  if ([10000,10001,10002].includes(Number(error?.cause?.code))) issue = 'auth'
  process.stdout.write(JSON.stringify({ error: issue }))
}
