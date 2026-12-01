import {test} from 'node:test';
import assert from 'node:assert/strict';
import {createHmac} from 'node:crypto';
import dispatcher from '../../../cloudfunctions/reading-sync-dispatch/index.js';
import * as periodModule from '../periods.mjs';
const env={READING_SYNC_SIGNING_KEY:'synthetic-api-key-'+'a'.repeat(40),READING_WORKER_SIGNING_KEY:'synthetic-worker-key-'+'b'.repeat(40),READING_WORKER_URL:'https://seiwajyuku-reading-sync-test.sh.run.tcloudbase.com'};
const event={Type:'ReadingSyncContinuation',kind:'weekly',runDate:'2026-11-09',index:0};
const task={class_id:'synthetic-class',source_meeting_id:'synthetic-meeting',start:'2026-11-02',end:'2026-11-08',skip:false};
const tasks=Array.from({length:22},(_,i)=>({...task,class_id:'synthetic-class-'+i}));
const done={import_id:1,status:'SUCCESS',posting_completed:true,job_status:'SUCCEEDED'};

test('untrusted cloud calls cannot forge timers or continuations',()=>{
 const secret='synthetic-dispatch-key-'+'c'.repeat(40),runtime={READING_DISPATCH_SIGNING_KEY:secret};
 assert.throws(()=>dispatcher.verifyEvent(event,runtime));
 const signed=dispatcher.signEvent(event,secret,100);
 assert.deepEqual(dispatcher.verifyEvent(signed,runtime,100),event);
 assert.throws(()=>dispatcher.verifyEvent({...signed,index:3},runtime,100));
 assert.throws(()=>dispatcher.verifyEvent(signed,runtime,4000));
 assert.throws(()=>dispatcher.verifyEvent({Type:'Timer',TriggerName:'readingSyncWeekly'},runtime));
 const proof=createHmac('sha256',secret).update('timer\nreadingSyncWeekly').digest('hex');
 const timer={Type:'Timer',TriggerName:'readingSyncWeekly',runDate:'2026-01-01',index:30,Message:JSON.stringify({timer_signature:proof})};
 assert.deepEqual(dispatcher.verifyEvent(timer,runtime),{Type:'Timer',TriggerName:'readingSyncWeekly'});
 assert.throws(()=>dispatcher.verifyEvent({...timer,TriggerName:'readingSyncMonthly'},runtime));
});

test('signed clock verification cannot collect reports or write credits',async()=>{
 const key='synthetic-clock-key-'+'d'.repeat(40),old=process.env.READING_DISPATCH_SIGNING_KEY;
 process.env.READING_DISPATCH_SIGNING_KEY=key;
 try{
  const proof=createHmac('sha256',key).update('timer\nreadingSyncClockProbe').digest('hex');
  const reply=await dispatcher.main({Type:'Timer',TriggerName:'readingSyncClockProbe',Message:JSON.stringify({timer_signature:proof})});
  assert.equal(reply.status,'CLOCK_PROBE');assert.match(reply.business_date,/^\d{4}-\d{2}-\d{2}$/);
  await assert.rejects(dispatcher.main({Type:'Timer',TriggerName:'readingSyncClockProbe'}),/NOT_VERIFIED/);
 }finally{if(old===undefined)delete process.env.READING_DISPATCH_SIGNING_KEY;else process.env.READING_DISPATCH_SIGNING_KEY=old;}
});
test('month start Monday belongs exclusively to monthly trigger',async()=>{
 const result=await dispatcher.run({Type:'Timer',TriggerName:'readingSyncWeekly'},{env,periodModule,today:'2026-06-01',request:()=>assert.fail('must skip')});
 assert.equal(result.skipped,true);
});
test('one class is collected and imported, then the next class is explicitly dispatched',async()=>{
 const sent=[];
 const request=async(url,payload)=>{
  if(url.endsWith('/plan'))return tasks;
  if(url.endsWith('/collect'))return{...payload,file_sha256:'a'.repeat(64),workbook_base64:'synthetic'};
  assert.ok(url.endsWith('/imports'));return done;
 };
 const result=await dispatcher.run(event,{env,periodModule,request,dispatch:async e=>sent.push(e)});
 assert.equal(result.status,'SUCCESS');assert.equal(sent.length,1);assert.equal(sent[0].index,1);
});
test('uncertain upload looks up the saved file before downloading or uploading again',async()=>{
 const calls=[];
 const request=async(url,payload)=>{
  calls.push(url);
  if(url.endsWith('/plan'))return tasks;
  if(url.endsWith('/lookup'))return done;
  assert.fail('must not collect or reimport a saved source');
 };
 const result=await dispatcher.run({...event,file_sha256:'a'.repeat(64)},{env,periodModule,request,dispatch:async()=>{}});
 assert.equal(result.status,'SUCCESS');assert.equal(calls.length,2);
});
test('a verified success is skipped without reading or writing sources',async()=>{
 const result=await dispatcher.run(event,{env,periodModule,request:async url=>{assert.ok(url.endsWith('/plan'));return tasks.map(t=>({...t,skip:true}));},dispatch:async()=>{}});
 assert.equal(result.status,'SKIPPED_VERIFIED_SUCCESS');
});

test('signed recovery continues only through explicitly selected failed intervals',async()=>{
 const sent=[];
 const request=async(url,payload)=>url.endsWith('/plan')?tasks:url.endsWith('/collect')?{...payload,file_sha256:'a'.repeat(64),workbook_base64:'synthetic'}:done;
 await dispatcher.run({...event,index:1,recovery_indices:[1,4,7]},{env,periodModule,request,dispatch:async e=>sent.push(e)});
 assert.equal(sent[0].index,4);assert.deepEqual(sent[0].recovery_indices,[1,4,7]);
 await assert.rejects(dispatcher.run({...event,index:1,recovery_indices:[1,44]},{env,periodModule,request,dispatch:async()=>{}}),/RECOVERY_SCOPE/);
});
test('exhausted collection failure is recorded before advancing and never marked complete',async()=>{
 const calls=[];
 const request=async(url,payload)=>{
  calls.push(url);
  if(url.endsWith('/plan'))return tasks;
  if(url.endsWith('/outcome'))return{status:'FAILED'};
  throw Error('synthetic timeout');
 };
 const result=await dispatcher.run({...event,attempt:2},{env,periodModule,request,dispatch:async()=>{}});
 assert.equal(result.status,'FAILED');assert.ok(calls.some(p=>p.endsWith('/outcome')));
});
test('secrets cannot be forwarded to arbitrary worker hosts or redirects',()=>{
 for(const url of ['https://evil.invalid','https://seiwajyuku-reading-sync-test.sh.run.tcloudbase.com.evil.invalid','http://seiwajyuku-reading-sync-test.sh.run.tcloudbase.com','https://seiwajyuku-reading-sync-test.sh.run.tcloudbase.com/?token=bad'])assert.throws(()=>dispatcher.workerUrl(url));
 const a=dispatcher.signed('https://example.invalid/one',{n:1},env.READING_SYNC_SIGNING_KEY,1);
 const b=dispatcher.signed('https://example.invalid/two',{n:1},env.READING_SYNC_SIGNING_KEY,1);
 assert.notEqual(a.headers['X-Reading-Sync-Signature'],b.headers['X-Reading-Sync-Signature']);
 assert.ok(!JSON.stringify(a.headers).includes(env.READING_SYNC_SIGNING_KEY));
});

test('scheduled recovery queues only failed, missing and unfinished source intervals',async()=>{
 const sent=[];
 const stored=tasks.map(t=>({...t,skip:true,previous:done}));
 for(const [i,previous] of [[0,{status:'FAILED'}],[2,null],[3,{status:'PARTIAL_PENDING_IDENTITY'}],
  [4,{status:'NEEDS_REVIEW'}],[5,{status:'POSTING_PENDING',import_id:5}]]){
  stored[i]={...tasks[i],previous};
 }
 const deps={env,periodModule,today:'2026-11-09',request:async url=>{
  if(url.endsWith('/queue-recovery'))return {queued:1};
  assert.ok(url.endsWith('/plan'));return stored;},
  dispatch:async event=>sent.push(event)};
 const report=await dispatcher.run({Type:'Timer',TriggerName:'readingSyncRecovery'},deps);
 assert.deepEqual([report.status,report.success,report.partial,report.review,report.retryable],['RECOVERY_QUEUED',17,1,1,3]);
 assert.deepEqual(sent[0].recovery_indices,[0,2,5]);
 const audit=await dispatcher.run({Type:'Timer',TriggerName:'readingSyncAudit'},deps);
 assert.equal(audit.status,'INCOMPLETE');assert.equal(sent.length,1);
 const offDay=await dispatcher.run({Type:'Timer',TriggerName:'readingSyncRecovery'},{...deps,today:'2026-11-10',
  request:async url=>{assert.ok(url.endsWith('/queue-recovery'));return {queued:1};}});
 assert.equal(offDay.skipped,true);assert.equal(offDay.historical_queued,1);
});

test('manual queue reuses a saved import and completes only its leased interval',async()=>{
 const selected={class_id:'class-a',source_meeting_id:'meeting-a',start:'2026-11-09',end:'2026-11-15'};
 const results=[];
 const request=async(url,payload)=>{
  if(url.endsWith('/queue-claim'))return {...selected,job_id:'queue-id',lease:'lease-id',import_id:19};
  if(url.endsWith('/status')){
   assert.deepEqual(payload,{...selected,import_id:19});
   return {status:'PARTIAL_PENDING_IDENTITY',posting_completed:true,unmatched_rows:2,posted_entries:12};
  }
  assert.ok(url.endsWith('/queue-finish'));
  results.push(payload);
  return {accepted:true,status:payload.result.status};
 };
 const reply=await dispatcher.run({Type:'Timer',TriggerName:'readingSyncManualQueue'},{env,periodModule,request});
 assert.equal(reply.status,'PARTIAL_PENDING_IDENTITY');
 assert.deepEqual(results,[{class_id:'class-a',start:selected.start,end:selected.end,job_id:'queue-id',lease:'lease-id',
  result:{status:'PARTIAL_PENDING_IDENTITY',posting_completed:true,unmatched_rows:2,posted_entries:12,
   import_id:19,file_sha256:null}}]);
});
test('recovery reuses saved imports and preserves receipts when status polling fails',async()=>{
 const sent=[];
 const request=async(url,payload)=>{
  if(url.endsWith('/plan'))return tasks.map(t=>({...t,previous:{status:'POSTING_PENDING',import_id:9}}));
  assert.ok(url.endsWith('/status'));
  assert.equal(payload.import_id,9);
  throw Error('temporary status failure');
 };
 const result=await dispatcher.run({...event,attempt:2,recovery_indices:[0,1],receipt_recovery:true},{env,periodModule,request,dispatch:async e=>sent.push(e)});
 assert.equal(result.status,'FAILED');assert.equal(sent[0].index,1);assert.equal(sent[0].receipt_recovery,true);
});
