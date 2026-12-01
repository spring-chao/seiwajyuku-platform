"use strict";
const {createHash,createHmac,timingSafeEqual}=require('node:crypto');
const API='https://seiwajyuku-platform-api-287369-8-1453587887.sh.run.tcloudbase.com';
const FUNCTION='readingSyncDispatch';
const NAMESPACE='shengheshu-d2g2zyyl99f6c6fc2';
const TIMERS=new Set(['readingSyncWeekly','readingSyncMonthly','readingSyncClockProbe','readingSyncRecovery','readingSyncAudit','readingSyncManualQueue']);
const SAFE_WORKER_ERRORS = new Set([
 'AMBIGUOUS_MEETING','UNAPPROVED_MEETING','QUERY_RANGE_UNCONFIRMED','QUERY_RANGE_CHANGED',
 'EXPORT_TASK_ASSOCIATION_UNCERTAIN','DOWNLOAD_TIMEOUT','INVALID_WORKBOOK','SOURCE_CHANGED',
 'REQUEST_BUDGET','WORKER_BUSY','COLLECTION_NOT_VERIFIED'
]);
const RETRYABLE=new Set(['FAILED','POSTING_PENDING','SOURCE_SAVED_POSTING_NOT_CREATED']);
const sha=v=>createHash('sha256').update(v).digest('hex');
const mac=(k,v)=>createHmac('sha256',k).update(v).digest();

const eventMaterial=event=>JSON.stringify(Object.fromEntries(Object.entries(event).sort(([a],[b])=>a<b?-1:a>b?1:0)));
const matches=(a,b)=>typeof a==='string'&&a.length===64&&timingSafeEqual(Buffer.from(a),Buffer.from(b));
function signEvent(event,key,now=Math.floor(Date.now()/1000)){
 if(typeof key!=='string'||key.length<32)throw Error('EVENT_IDENTITY_NOT_CONFIGURED');
 const signature=createHmac('sha256',key).update(`event\n${now}\n${eventMaterial(event)}`).digest('hex');
 return{...event,auth_time:now,auth_signature:signature};
}
function verifyEvent(event,env=process.env,now=Math.floor(Date.now()/1000)){
 const key=env.READING_DISPATCH_SIGNING_KEY;
 if(typeof key!=='string'||key.length<32)throw Error('EVENT_IDENTITY_NOT_CONFIGURED');
 if(event.Type==='Timer'){
  if(!TIMERS.has(event.TriggerName))throw Error('INVALID_TIMER_IDENTITY');
  const message=JSON.parse(event.Message||'{}');
  const expected=createHmac('sha256',key).update('timer\n'+event.TriggerName).digest('hex');
  if(!matches(message.timer_signature,expected))throw Error('INVALID_TIMER_IDENTITY');
  // A timer cannot supply an arbitrary date/index/kind, even if its static
  // schedule proof is replayed. Business dates always come from Shanghai now.
  return{Type:'Timer',TriggerName:event.TriggerName};
 }
 const {auth_time,auth_signature,...payload}=event;
 if(!Number.isInteger(auth_time)||Math.abs(now-auth_time)>3600)throw Error('INVALID_EVENT_IDENTITY');
 const expected=signEvent(payload,key,auth_time).auth_signature;
 if(!matches(auth_signature,expected))throw Error('INVALID_EVENT_IDENTITY');
 return payload;
}

function signed(url,payload,key,now=Math.floor(Date.now()/1000)){
 if(typeof key!=='string'||key.length<32)throw Error('SIGNING_NOT_CONFIGURED');
 const target=new URL(url);
 if(target.protocol!=='https:'||target.username||target.password||target.search||target.hash)throw Error('INVALID_TARGET');
 const body=JSON.stringify(payload);
 const signature=createHmac('sha256',key).update(['POST',target.pathname,String(now),sha(body)].join('\n')).digest('hex');
 return{body,headers:{'Content-Type':'application/json','X-Reading-Sync-Time':String(now),'X-Reading-Sync-Signature':signature}};
}

async function call(url,payload,key){
 const request=signed(url,payload,key);
 const response=await fetch(url,{method:'POST',...request,redirect:'error',signal:AbortSignal.timeout(55000)});
 if(!response.ok){
  if(url.endsWith('/collect')){
   const failure=await response.json().catch(()=>null);
   if(SAFE_WORKER_ERRORS.has(failure?.error))throw Error(failure.error);
  }
  throw Error('UPSTREAM_NOT_VERIFIED');
 }
 const result=await response.json();
 if(result.success!==true||!result.data)throw Error('UPSTREAM_NOT_VERIFIED');
 return result.data;
}

async function enqueue(event,env=process.env,now=Math.floor(Date.now()/1000)){
 const id=env.TENCENTCLOUD_SECRETID,key=env.TENCENTCLOUD_SECRETKEY,token=env.TENCENTCLOUD_SESSIONTOKEN;
 if(!id||!key||!token)throw Error('RUNTIME_IDENTITY_UNAVAILABLE');
 const body=JSON.stringify({FunctionName:FUNCTION,Namespace:NAMESPACE,InvocationType:'Event',Qualifier:'$LATEST',ClientContext:JSON.stringify(signEvent(event,env.READING_DISPATCH_SIGNING_KEY,now))});
 const host='scf.tencentcloudapi.com',type='application/json; charset=utf-8',day=new Date(now*1000).toISOString().slice(0,10);
 const scope=`${day}/scf/tc3_request`;
 const canonical=`POST\n/\n\ncontent-type:${type}\nhost:${host}\n\ncontent-type;host\n${sha(body)}`;
 const signature=mac(mac(mac(mac('TC3'+key,day),'scf'),'tc3_request'),`TC3-HMAC-SHA256\n${now}\n${scope}\n${sha(canonical)}`).toString('hex');
 const response=await fetch('https://'+host+'/',{method:'POST',body,redirect:'error',signal:AbortSignal.timeout(8000),headers:{'Content-Type':type,'X-TC-Action':'Invoke','X-TC-Version':'2018-04-16','X-TC-Region':'ap-shanghai','X-TC-Timestamp':String(now),'X-TC-Token':token,Authorization:`TC3-HMAC-SHA256 Credential=${id}/${scope}, SignedHeaders=content-type;host, Signature=${signature}`}});
 const data=await response.json();
 if(!response.ok||data.Response?.Error||!data.Response?.RequestId)throw Error('CONTINUATION_NOT_ACCEPTED');
}

function workerUrl(raw){
 const url=new URL(raw);
 if(url.protocol!=='https:'||!/^seiwajyuku-reading-sync-[a-z0-9-]+\.sh\.run\.tcloudbase\.com$/.test(url.hostname)||url.port||url.username||url.password||url.search||url.hash||!['','/'].includes(url.pathname))throw Error('WORKER_NOT_CONFIGURED');
 return url.origin+'/collect';
}

async function syncTask(selected, progress, env, request) {
 const api=(route,extra)=>request(API+'/api/v1/internal/reading-sync/'+route,{...selected,...extra},env.READING_SYNC_SIGNING_KEY);
 let result;
 if(progress.importId){
  result=await api('status',{import_id:progress.importId});
 } else {
  if(progress.digest){
   const previous=await api('lookup',{file_sha256:progress.digest});
   if(previous.import_id)result=previous;
  }
  if(!result){
   const collected=await request(workerUrl(env.READING_WORKER_URL),selected,env.READING_WORKER_SIGNING_KEY);
   if(Object.entries(selected).some(([key,value])=>collected[key]!==value)||!collected.workbook_base64)throw Error('SOURCE_CHANGED');
   if(!/^[a-f0-9]{64}$/.test(collected.file_sha256||''))throw Error('WORKBOOK_DIGEST_MISSING');
   progress.digest=collected.file_sha256;
   result=await api('imports',{workbook_base64:collected.workbook_base64,expected_rows:collected.expected_rows});
  }
 }
 progress.importId=result.import_id||progress.importId;
 if(result.status==='SOURCE_SAVED_POSTING_NOT_CREATED')result=await api('resume',{import_id:result.import_id});
 return result;
}

async function runQueue(env,request){
 const api=(route,body)=>request(API+'/api/v1/internal/reading-sync/'+route,body,env.READING_SYNC_SIGNING_KEY);
 const task=await api('queue-claim',{});
 if(!task.job_id)return {status:'IDLE'};
 const {class_id,source_meeting_id,start,end,job_id,lease}=task;
 const progress={importId:task.import_id,digest:task.file_sha256};
 let result;
 try{
  result=await syncTask({class_id,source_meeting_id,start,end},progress,env,request);
 }catch(error){
  result={status:'RETRY',error_code:SAFE_WORKER_ERRORS.has(error.message)?error.message:'SOURCE_OR_POSTING_NOT_VERIFIED'};
 }
 const fields=['status','saved_rows','unmatched_rows','posted_entries','posted_points','posting_completed','source_only','empty_report','error_code'];
 const snapshot=Object.fromEntries(fields.filter(key=>result[key]!==undefined).map(key=>[key,result[key]]));
 const receipt=await api('queue-finish',{class_id,start,end,job_id,lease,
  result:{...snapshot,import_id:progress.importId||null,file_sha256:progress.digest||null}});
 if(!receipt.accepted)return {status:'LEASE_CHANGED'};
 return {class_id,start,end,...receipt};
}

function earlierIntervals(periods, runDate) {
 const unique=new Map();
 for(let days=1;days<=35;days++){
  const day=new Date(Date.parse(runDate+'T00:00:00Z')-days*86400000);
  if(day.getUTCDate()!==1&&day.getUTCDay()!==1)continue;
  const date=day.toISOString().slice(0,10);
  for(const interval of periods(day.getUTCDate()===1?'monthly':'weekly',date)){
   unique.set(interval.start+':'+interval.end,interval);
  }
 }
 return [...unique.values()];
}

async function run(event,{env=process.env,request=call,dispatch=enqueue,today,periodModule}={}){
 if(!['Timer','ReadingSyncContinuation','ReadingSyncManual'].includes(event.Type))throw Error('INVALID_EVENT');
 const {periods,shanghaiToday}=periodModule||await import('./periods.mjs');
 const runDate=event.runDate||today||shanghaiToday();
 const recoverySweep=event.TriggerName==='readingSyncRecovery';
 const auditSweep=event.TriggerName==='readingSyncAudit';
 if(event.TriggerName==='readingSyncManualQueue')return runQueue(env,request);
 const historical=recoverySweep ? await request(API+'/api/v1/internal/reading-sync/queue-recovery',
  {intervals:earlierIntervals(periods,runDate)},env.READING_SYNC_SIGNING_KEY).catch(()=>({queued:0,failed:true})) : null;
 const scheduledKind=event.TriggerName==='readingSyncMonthly'?'monthly':event.TriggerName==='readingSyncWeekly'?'weekly':null;
 const kind=event.kind||scheduledKind||((recoverySweep||auditSweep)?(
  runDate.endsWith('-01')?'monthly':new Date(runDate+'T00:00:00Z').getUTCDay()===1?'weekly':null
 ):null);
 if((recoverySweep||auditSweep)&&!kind)return{skipped:true,reason:'NO_SCHEDULED_SYNC_TODAY',
  historical_queued:historical?.queued??0,historical_check_failed:historical?.failed??false};
 const intervals=periods(kind,runDate);
 if(!intervals.length)return{skipped:true,reason:'MONTHLY_OWNS_THIS_DATE'};
 const index=event.index??0,attempt=event.attempt??0,polls=event.polls??0;
 if(!Number.isInteger(index)||index<0||index>=44||!Number.isInteger(attempt)||attempt<0||attempt>2||!Number.isInteger(polls)||polls<0||polls>30)throw Error('INVALID_CONTINUATION');
 const tasks=await request(API+'/api/v1/internal/reading-sync/plan',{intervals},env.READING_SYNC_SIGNING_KEY);
 if(!Array.isArray(tasks)||tasks.length!==22*intervals.length)throw Error('PLAN_INCOMPLETE');
 if(recoverySweep||auditSweep){
  const counts={success:0,partial:0,review:0,retryable:0};
  const recoveryIndices=[];
  tasks.forEach((task,i)=>{
   const prior=task.previous;
   if(task.skip)counts.success++;
   else if(!prior||RETRYABLE.has(prior.status)){
    counts.retryable++;
    recoveryIndices.push(i);
   }else if(prior.status==='PARTIAL_PENDING_IDENTITY')counts.partial++;
   else counts.review++;
  });
  if(recoverySweep&&recoveryIndices.length){
   await dispatch({Type:'ReadingSyncContinuation',kind,runDate,index:recoveryIndices[0],
    recovery_indices:recoveryIndices,receipt_recovery:true},env);
  }
  return {status:counts.success===tasks.length?'SUCCESS':recoverySweep&&recoveryIndices.length?'RECOVERY_QUEUED':'INCOMPLETE',
    kind,runDate,intervals,total:tasks.length,...counts,
    ...(recoverySweep?{historical_queued:historical.queued,historical_check_failed:historical.failed??false}:{})};
 }
 const recoveryIndices=event.recovery_indices;
 if(recoveryIndices!==undefined&&(!Array.isArray(recoveryIndices)||!recoveryIndices.length||recoveryIndices.length>44||recoveryIndices.some((n,i)=>!Number.isInteger(n)||n<0||n>=tasks.length||(i>0&&n<=recoveryIndices[i-1]))||!recoveryIndices.includes(index)))throw Error('INVALID_RECOVERY_SCOPE');
 if(event.receipt_recovery===true&&!recoveryIndices)throw Error('INVALID_RECOVERY_SCOPE');
 const continuation={Type:'ReadingSyncContinuation',kind,runDate,...(recoveryIndices?{recovery_indices:recoveryIndices}:{}),
  ...(event.receipt_recovery===true?{receipt_recovery:true}:{})};
 const task=tasks[index];
 const next=async()=>{const selected=recoveryIndices?recoveryIndices.find(n=>n>index):index+1;if(selected!==undefined&&selected<tasks.length)await dispatch({...continuation,index:selected},env);};
 if(task.skip||(event.receipt_recovery===true&&task.previous&&!RETRYABLE.has(task.previous.status))){
  await next();return{class_id:task.class_id,start:task.start,end:task.end,status:task.skip?'SKIPPED_VERIFIED_SUCCESS':'SKIPPED_MANUAL_REVIEW'};
 }
 const selected={class_id:task.class_id,source_meeting_id:task.source_meeting_id,start:task.start,end:task.end};
 const importId=event.import_id||(event.receipt_recovery===true?task.previous?.import_id:null);
 let result;
 const progress={importId,digest:event.file_sha256};
 try{
  result=await syncTask(selected,progress,env,request);
 }catch{
  if(attempt<2){await dispatch({...continuation,index,attempt:attempt+1,import_id:progress.importId,file_sha256:progress.digest,polls},env);return{...selected,status:'RETRY_PENDING'};}
  // Preserve an existing source receipt so a transient status failure cannot
  // turn a posting recovery into another collection.
  if(!progress.importId)await request(API+'/api/v1/internal/reading-sync/outcome',{...selected,error_code:'SOURCE_OR_POSTING_NOT_VERIFIED'},env.READING_SYNC_SIGNING_KEY);
  await next();return{...selected,status:'FAILED',error_code:'SOURCE_OR_POSTING_NOT_VERIFIED'};
 }
 if(!result.posting_completed&&!result.source_only&&result.status!=='NEEDS_REVIEW'
  &&result.job_status!=='NEEDS_REVIEW'&&result.job_status!=='PAUSED'&&result.job_status!=='FAILED'&&polls<30){
  await new Promise(resolve=>setTimeout(resolve,10000));
  await dispatch({...continuation,index,import_id:result.import_id,polls:polls+1},env);
 }else await next();
 return{...selected,...result};
}

// Let SCF record a failed invocation and apply its retry policy. Do not turn a
// dispatch/plan failure into a successful invocation containing a FAILED word.
exports.main=async event=>{try{
 const verified=verifyEvent(event);
 if(verified.Type==='Timer'&&verified.TriggerName==='readingSyncClockProbe'){
  const {shanghaiToday}=await import('./periods.mjs');
  return{status:'CLOCK_PROBE',at:new Date().toISOString(),business_date:shanghaiToday()};
 }
 const report=await run(verified);
 if(verified.TriggerName==='readingSyncRecovery'||verified.TriggerName==='readingSyncAudit'){
  const log=report.status==='INCOMPLETE'||report.historical_check_failed?console.warn:console.info;
  log(JSON.stringify({event:'READING_SYNC_SCHEDULED_CHECK',trigger:verified.TriggerName,...report}));
 }
 return report;
}catch{throw Error('READING_SYNC_DISPATCH_NOT_VERIFIED');}};
exports.run=run;
exports.signed=signed;
exports.workerUrl=workerUrl;
exports.signEvent=signEvent;
exports.verifyEvent=verifyEvent;
