import test from 'node:test'
import assert from 'node:assert/strict'
import {check, decide, releaseKey} from './watch.mjs'

const now = Date.now()
const ago = minutes => now - minutes * 60000
const success = minutes => ({status:'completed',conclusion:'success',updated_at:new Date(ago(minutes)).toISOString()})
const release = {id:1,tag_name:'2.2.2',published_at:'2027-01-02',assets:[
  {id:2,name:'app.ipa',state:'uploaded',size:15}]}

test('IPA upload and replacements, pre-release and tag filtering', () => {
  const key = releaseKey({}, [release])
  const next = {...release, id:3, published_at:'2027-01-03', prerelease:true}
  assert.equal(releaseKey({}, [release,{...next,assets:[{name:'a.ipa',state:'new'}]}]),key)
  assert.notEqual(releaseKey({}, [release,next]),key)
  assert.equal(releaseKey({includePrereleases:false},[next,release]),key)
  assert.equal(releaseKey({tagPrefix:'v'}, [release]),'no-recent-ipa')
  assert.notEqual(releaseKey({}, [{...release,assets:[{...release.assets[0],id:4}]}]),key)
})

test('busy runs, queue timeout and backoff after dispatch', () => {
  assert.equal(decide({},[success(89)],0,now),'idle')
  assert.equal(decide({},[success(90)],0,now),'stale')
  for (const [i,minutes] of [90,120,180,240,240].entries()) {
    assert.equal(decide({sent:ago(minutes-1),attempts:i},[],0,now),'idle')
    assert.equal(decide({sent:ago(minutes),attempts:i},[],0,now),'stale')
  }
  assert.equal(decide({sent:ago(110),attempts:3},[success(95)],0,now),'stale')
  assert.equal(decide({},[{status:'in_progress'}],1,now),'wait')
  for (const m of [10,21]) assert.equal(decide({},[{status:'queued',created_at:new Date(ago(m)).toISOString()}],1,now),m===10?'wait':'change')
})

test('dispatch only on change, preserve failed observations and retry rejected dispatch', async t => {
  let saved, calls=0, offline=false, reject=false
  const env = {GITHUB_TOKEN:'test', STATE:{get:()=>JSON.parse(saved||'null'),put:(_,v)=>{saved=v}}}
  t.mock.method(globalThis,'fetch',async (url,opts) => {
    if (!url.startsWith('https://api.github.com/')) assert.equal(opts.headers,undefined)
    if (url.endsWith('apps.config.json')) return Response.json([{repo:'a/b',bundle:'app',name:'app'},{paused:true}])
    if (url.includes('/runs?')) return Response.json({workflow_runs:[success(1)]})
    if (url.endsWith('/dispatches')) {
      assert.equal(opts.method,'POST')
      calls++
      return new Response(null,{status:reject?403:204})
    }
    return offline ? new Response(null,{status:500}) : Response.json([release])
  })
  reject=true
  await assert.rejects(check(env,now),/403/)
  assert.equal(saved,undefined)
  reject=false
  assert.equal((await check(env,now)).reason,'change')
  offline=true
  assert.deepEqual((await check(env,now+310000)).failed,['app'])
  offline=false
  assert.equal((await check(env,now+620000)).reason,'idle')
  assert.equal(calls,2)
})

test('288 healthy checks need only 24 writes, with immediate saves for changes and recovery', async t => {
  let saved, writes=0, dispatches=0, redirect=false, id=1, tick=now
  const env = {GITHUB_TOKEN:'test',STATE:{get:()=>JSON.parse(saved||'null'),put:(_,v)=>{writes++;saved=v}}}
  t.mock.method(console,'log',()=>{})
  t.mock.method(globalThis,'fetch',async (url,opts) => {
    assert.equal(opts.redirect,'manual')
    if (url.endsWith('apps.config.json')) return Response.json([{repo:'a/b',bundle:'app',name:'app'}])
    if (url.includes('/runs?')) return Response.json({workflow_runs:[{...success(1),updated_at:new Date(tick-60000).toISOString()}]})
    if (url.endsWith('/dispatches')) {
      dispatches++
      return new Response(null,{status:204})
    }
    if (redirect) return Response.redirect('https://example.org/')
    return Response.json([{...release,id}])
  })
  const run = i => {
    tick = now + i * 300000
    return check(env,tick)
  }
  for(let i=0;i<288;i++) await run(i)
  assert.equal(writes,24)
  assert.equal(dispatches,1)
  await run(288)
  redirect=true
  assert.deepEqual((await run(289)).failed,['app'])
  await run(290)
  assert.equal(writes,26)
  redirect=false
  await run(291)
  assert.equal(writes,27)
  id++
  assert.equal((await run(292)).reason,'change')
  assert.equal(writes,28)
  assert.equal(dispatches,2)
})
