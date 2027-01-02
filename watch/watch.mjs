// Only a scheduled handler. Publishing and IPA verification stay in refresh.yml.
const api = 'https://api.github.com/repos/'
const repo = 'bbnotcode/ipa-source'
const workflow = repo + '/actions/workflows/refresh.yml'
const minute = 60000
const delay = [90, 120, 180, 240]

async function request(url, options = {}) {
  const res = await fetch(url, {redirect: 'manual', signal: AbortSignal.timeout(12000), ...options})
  if (!res.ok) throw new Error('HTTP ' + res.status)
  return res
}

async function github(token, path, post = false) {
  const res = await request(api + path, {
    headers: {'User-Agent': 'ipa-source-watch', Authorization: 'Bearer ' + token,
      'Content-Type': 'application/json'},
    ...(post ? {method: 'POST', body: JSON.stringify({ref: 'main'})} : {})
  })
  if (!post) return res.json()
}

export function releaseKey(cfg, releases) {
  const pattern = new RegExp('^(?:' + (cfg.asset || '.*') + ')$', 'i')
  for (const r of releases.filter(r => !r.draft && r.tag_name.startsWith(cfg.tagPrefix || '')
      && (!r.prerelease || cfg.includePrereleases !== false))
      .sort((a,b) => b.published_at.localeCompare(a.published_at))) {
    const files = r.assets.filter(a => a.state === 'uploaded' && /\.ipa$/i.test(a.name)
      && pattern.test(a.name))
    if (files.length) return JSON.stringify([r.id, r.published_at, files.map(a => [a.id, a.updated_at, a.size])])
  }
  return 'no-recent-ipa'
}

async function observe(cfg, token) {
  if (cfg.provider === 'avplay') {
    const html = await (await request('https://javrocket.top/')).text()
    const version = html.match(/当前版本\s*[:：]\s*([^\s<]+)/)?.[1]
    const link = [...html.matchAll(/href=["']([^"']+\.ipa)["']/gi)].find(m => version && m[1].includes(version))
    if (!link) throw new Error('AvPlay metadata missing')
    return link[1]
  }
  if (cfg.provider === 'one') {
    const data = await (await request('https://yu9191.pages.dev/altsource.json')).json()
    const v = data.apps.find(a => a.bundleIdentifier === cfg.bundle)?.versions[0]
    if (!v?.sha256) throw new Error('One metadata missing')
    return JSON.stringify([v.version, v.buildVersion, v.sha256, v.downloadURL])
  }
  if (!/^[\w.-]+\/[\w.-]+$/.test(cfg.repo)) throw new Error('Invalid repository')
  return releaseKey(cfg, await github(token, cfg.repo + '/releases?per_page=5'))
}

export function decide(state, runs, changed, now) {
  const success = runs.find(r => r.conclusion === 'success')
  const last = success ? Date.parse(success.updated_at) : 0
  const busy = runs.some(r => r.status !== 'completed' &&
    (r.status === 'in_progress' || now - Date.parse(r.created_at) < 20 * minute))
  if (busy || now - (state.sent || 0) < 5 * minute) return 'wait'
  if (changed) return 'change'
  const attempts = last > (state.sent || 0) ? 0 : state.attempts || 0
  if (now - Math.max(last, state.sent || 0) >= delay[Math.min(attempts, 3)] * minute)
    return 'stale'
  return 'idle'
}

export async function check(env, now = Date.now()) {
  const token = env.GITHUB_TOKEN
  if (!token) throw new Error('Missing GITHUB_TOKEN')
  const [config, history, previous] = await Promise.all([
    request('https://raw.githubusercontent.com/' + repo + '/main/apps.config.json').then(r => r.json()),
    github(token, workflow + '/runs?branch=main&per_page=20'),
    env.STATE.get('watch-v1', 'json')
  ])
  const state = previous || {}
  const active = config.filter(c => !c.paused)
  const snapshot = {}
  const failed = []
  for (let i = 0; i < active.length; i += 4) {
    await Promise.all(active.slice(i, i+4).map(async cfg => {
      try { snapshot[cfg.bundle] = await observe(cfg, token) }
      catch {
        failed.push(cfg.name)
        if (state.snapshot?.[cfg.bundle]) snapshot[cfg.bundle] = state.snapshot[cfg.bundle]
      }
    }))
  }
  const changed = Object.keys(snapshot).filter(k => snapshot[k] !== state.snapshot?.[k]).sort()
  failed.sort()
  const runs = history.workflow_runs
  const reason = decide(state, runs, changed.length, now)
  if (reason === 'change' || reason === 'stale') {
    await github(token, workflow + '/dispatches', true)
    const recovered = runs.some(r => r.conclusion === 'success' && Date.parse(r.updated_at) > (state.sent || 0))
    state.attempts = reason === 'change' ? 0 : (recovered ? 0 : state.attempts || 0) + 1
    state.sent = now
  }
  // Never consume changes while another refresh is running or dispatch failed.
  const old = state.result
  const removed = Object.keys(state.snapshot || {}).some(k => !(k in snapshot))
  if (reason !== 'wait') state.snapshot = snapshot
  const result = {at: new Date(now).toISOString(), reason, count: active.length, changed, failed}
  // Busy/idle transitions alone do not affect the next decision.
  const heartbeat = !old || !(now - Date.parse(old.at) < 60 * minute)
  const write = heartbeat || reason === 'change' || reason === 'stale' ||
    (removed && reason !== 'wait') || old.count !== result.count ||
    JSON.stringify(old.failed) !== JSON.stringify(failed)
  if (write) await env.STATE.put('watch-v1', JSON.stringify({...state, result}))
  result.wroteKV = write
  console.log(JSON.stringify(result))
  return result
}

export default {
  async scheduled(event, env) {
    if (!env.GITHUB_TOKEN) {
      console.warn('Watcher pending GITHUB_TOKEN setup')
      return
    }
    await check(env)
  }
}
