/* Host transport only. User source runs in QuickJS-Wasm, NEVER node:vm/eval.
 * QuickJS-emscripten 0.31.0 MIT + Node 22 REPL await transform MIT.
 */
'use strict';
const {getQuickJS} = require('./js_runtime/node_modules/quickjs-emscripten');
const {processTopLevelAwait} = require('./js_runtime/repl_await.cjs');
const readline = require('node:readline');
const {readFileSync} = require('node:fs');
const path = require('node:path');
const write = obj => process.stdout.write(JSON.stringify(obj) + '\n');
async function main() {
  const qjs = await getQuickJS();
  const runtime = qjs.newRuntime();
  runtime.setMemoryLimit(64 * 1024 * 1024);
  runtime.setMaxStackSize(512 * 1024);
  let active = null;
  runtime.setInterruptHandler(() => !active || Date.now() > active.deadline);
  runtime.setModuleLoader(() => { throw new Error('module_import_disabled'); });
  const vm = runtime.newContext();
  let callId = 0;
  const pending = new Map();
  const emit = vm.newFunction('desktopBridge', serialized => {
    const m = JSON.parse(vm.getString(serialized));
    if (!active || active.token !== m.token || !active.open) {
      if (active) active.error='expired_code_execution';
      throw new Error('expired_code_execution');
    }
    if (++active.calls > 1000) { active.error='code_action_limit'; throw new Error('code_action_limit'); }
    const id = ++callId;
    pending.set(id, {local: m.id, run: active.id});
    write({type:'call', run:active.id, id, method:m.method, args:m.args});
  });
  // Bootstrap needs an interrupt allowance but can never request desktop input.
  active = {deadline: Date.now()+5000, open:false};
  const factory = vm.unwrapResult(vm.evalCode(readFileSync(path.join(__dirname,'desktop_sdk.js'),'utf8')));
  active = null;
  function pump() {
    do {
      const result = runtime.executePendingJobs(10000);
      if (result.error) { const error=vm.dump(result.error); result.error.dispose(); throw new Error(error.message || 'pending_job_failed'); }
    } while (runtime.hasPendingJob());
  }
  function finishIfReady() {
    if (!active || !active.settled || pending.size) return;
    pump();
    if (pending.size) return;
    const run=active;
    run.open=false;
    active=null;
    let value=JSON.stringify(run.value ?? null);
    if(value.length>16000) value=JSON.stringify({truncated:true,preview:value.slice(0,16000)});
    write({type:'done',run:run.id,ok:!run.error,value_json:run.error ? null : value,error:run.error || null});
    run.deliver.dispose();
  }
  function start(m) {
    if (active) throw new Error('overlapping_execution');
    const token = require('node:crypto').randomBytes(24).toString('hex');
    active={id:m.run,token,open:true,deadline:Date.now()+m.timeout_ms,calls:0,settled:false};
    const tokenHandle=vm.newString(token);
    const sdk=vm.unwrapResult(vm.callFunction(factory,vm.undefined,emit,tokenHandle));
    tokenHandle.dispose();
    active.deliver=vm.getProp(sdk,'deliver');
    vm.setProp(vm.global,'__kaitRunCapabilities',sdk);
    sdk.dispose();
    // Exact Node REPL await transformer, backed by Acorn, not a language parser
    // invented here. Hoisted global lexical bindings persist across executions.
    let code=processTopLevelAwait('await 0;\n'+m.code);
    code=code.replace('(async () => { ', '(async () => { const {desktop,console}=globalThis.__kaitRunCapabilities; delete globalThis.__kaitRunCapabilities; ');
    const result=vm.evalCode(code,'desktop-run');
    if (result.error) {
      const e=vm.dump(result.error); result.error.dispose();
      active.error=String(e.message||e).slice(0,1000);active.settled=true;
      finishIfReady();return;
    }
    const promise=result.value;
    vm.resolvePromise(promise).then(outcome=>{
      if (!active || active.id!==m.run) return;
      if(outcome.error){const e=vm.dump(outcome.error);outcome.error.dispose();active.error=String(e.message||e).slice(0,1000);}
      else {active.value=vm.dump(outcome.value)?.value;outcome.value.dispose();}
      active.settled=true;
      finishIfReady();
    }).catch(()=>process.exit(3));
    promise.dispose();
    pump();
  }
  const lines=readline.createInterface({input:process.stdin,crlfDelay:Infinity});
  lines.on('line', line=>{
    try {
      const m=JSON.parse(line);
      if(m.type==='run') start(m);
      else if(m.type==='reply' && active && m.run===active.id && pending.has(m.id)) {
        const p=pending.get(m.id);pending.delete(m.id);
        const arg=vm.newString(JSON.stringify({...m,id:p.local}));
        const result=vm.callFunction(active.deliver,vm.undefined,arg);arg.dispose();
        if(result.error){result.error.dispose();throw new Error('reply_delivery_failed');}
        result.value.dispose();pump();finishIfReady();
      }
    } catch(e) {
      write({type:'fatal',error:String(e.message||e).slice(0,1000)});process.exit(2);
    }
  });
  lines.on('close',()=>process.exit(0));
  write({type:'ready',protocol:1,engine:'quickjs-emscripten-0.31.0'});
}
main().catch(()=>process.exit(2));
