// Run after build. Replace the transport before importing any bundled dependency.
import assert from 'node:assert/strict'
import { spawnSync } from 'node:child_process'

if (process.argv.includes('--fixture')) {
  const responses = {
    '/deviceprofile/v4': {code:1100, detail:{deviceId:'example'}},
    '/general/v1/gen_scan/login': {scanId:'testTicket',scanUrl:'https://example.invalid'},
    '/general/v1/scan_status': {scanCode:'confirmed'},
    '/user/auth/v1/token_by_scan_code': {token:'fixture'},
    '/user/oauth2/v2/grant': {code:'synthetic'},
    '/web/v1/user/auth/generate_cred_by_code': {token:'expired',cred:'fake',userId:'fiction'},
    '/web/v1/auth/refresh': {token:'refreshed'},
    '/api/v1/game/player/binding': {list:[{appCode:'arknights',bindingList:[
      {uid:'0000001',nickName:'Doctor',isOfficial:true,channelName:'官服'},
      {uid:'0000002',nickName:'Other',isOfficial:false,channelName:'B服'},
    ]}]},
    '/api/v1/game/player/info': {status:{name:'Doctor',uid:'0000001'},currentTs:1234567,chars:[]},
  }
  globalThis.fetch=async (input,opts)=>{
    const {pathname,searchParams}=new URL(input.url??input)
    if (!Object.hasOwn(responses,pathname) || opts.redirect !== 'error' ||
        (pathname.endsWith('/info') && searchParams.get('uid') !== '0000001')) process.exit(23)
    const data=responses[pathname]
    return Response.json(pathname==='/deviceprofile/v4'?data:{code:0,msg:'OK',type:1,status:0,data})
  }
  await import('../../server/bridge/skland.mjs')
} else {
  const run=(body)=>{
    const p=spawnSync(process.execPath,[process.argv[1],'--fixture'],{
      input:JSON.stringify(body),encoding:'utf8',timeout:10000,windowsHide:true,
    })
    assert.equal(p.status,0,p.stderr)
    const result=JSON.parse(p.stdout)
    assert.equal(result.error,undefined,body.action)
    return result
  }
  const start=run({action:'start'})
  assert.equal(start.scanId,'testTicket')
  const targets=[{server:'official',uid:'0000001'}]
  const poll=run({action:'poll',scanId:start.scanId,session:{did:start.did},targets})
  assert.equal(poll.state,'ready')
  assert.equal(poll.records.length,1)
  const read=run({action:'read',session:poll.session,targets,renew:true})
  assert.equal(read.session.token,'refreshed')
  assert.equal(read.records[0].info.status.name,'Doctor')
  assert.deepEqual(run({action:'read',session:read.session,targets:[{server:'bilibili',uid:'0000001'}]}).records,[])
  console.log('Offline bridge OK: QR, sign-in, read, renewal, channel isolation')
}
