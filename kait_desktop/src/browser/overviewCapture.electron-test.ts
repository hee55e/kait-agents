// Opt-in owned Electron regression. Compile to a temporary outDir (not dist-app),
// then run: electron <outDir>/browser/overviewCapture.electron-test.js <output-dir>
// NODE_PATH must include kait_desktop/node_modules for a temporary build.
// Optional OVERVIEW_SERVICE_BUILD selects a separately compiled counterfactual.
require("node:module").Module._initPaths(); // Electron does not initialize NODE_PATH automatically.
const { app, BrowserWindow, webContents, nativeImage } = require("electron");
const fs = require("node:fs");
const path = require("node:path");
const assert = require("node:assert/strict");
const sharp = require("sharp");
const output = path.resolve(process.argv[2]);
fs.mkdirSync(output, {recursive:true});
app.setPath("userData", path.join(output, "owned-profile"));
app.whenReady().then(async () => {
  let window: any;
  let receipt: any = {pid:process.pid, versions:process.versions};
  try {
    window = new BrowserWindow({width:1080,height:840,show:false,webPreferences:{webviewTag:true,nodeIntegration:true,contextIsolation:false,backgroundThrottling:false}});
    await window.loadURL('data:text/html,<body style="margin:0"><webview id="g" style="width:1041px;height:733px" src="about:blank"></webview>');
    const id = await window.webContents.executeJavaScript(`new Promise(resolve=>{const g=document.getElementById('g');g.addEventListener('dom-ready',()=>resolve(g.getWebContentsId()),{once:true});try {const id=g.getWebContentsId();if(id)resolve(id);}catch{}})`);
    const guest = webContents.fromId(id);
    const colors = Array.from({length:30}, (_: any,i: number)=>[(i*71+23)%256,(i*47+61)%256,(i*29+103)%256]);
    const html = '<html><style>*{margin:0}html{scroll-behavior:auto}</style><body>'+colors.map((color: number[])=>'<div style="height:400px;background:rgb('+color.join(',')+')"></div>').join('')+'</body></html>';
    await guest.loadURL('data:text/html,'+encodeURIComponent(html));
    window.showInactive();
    await new Promise(resolve=>setTimeout(resolve,500));
    await guest.executeJavaScript('scrollTo(0,157)');
    const servicePath = process.env['OVERVIEW_SERVICE_BUILD'] || path.join(__dirname,'aiControlService.js');
    const {createAIBrowserControlService} = require(servicePath);
    const service = createAIBrowserControlService({electronWebContents:webContents,nativeImage,logger:{info(){},error(){},debug(){}}});
    assert.equal(service.registerHost('owned-regression',window.webContents,{guestContentsId:id}).success,true);
    const result = await service.overview('owned-regression',{max_height:12000,total_timeout_ms:60000,settle_ms:50,max_sweeps:1,max_scroll_steps:30});
    receipt.servicePath = servicePath;
    receipt.result = {...result, screenshot:undefined, screenshot_b64:undefined};
    assert.equal(result.success,true,result.error);
    const png = Buffer.from(result.screenshot,'base64');
    fs.writeFileSync(path.join(output,'overview.png'),png);
    const {data,info} = await sharp(png).removeAlpha().raw().toBuffer({resolveWithObject:true});
    receipt.samples = colors.map((_: any,i: number)=>Array.from(data.subarray(((i*400+200)*info.width+50)*info.channels,((i*400+200)*info.width+50)*info.channels+3)));
    receipt.expected = colors;
    receipt.scroll = await guest.executeJavaScript('scrollY');
    assert.equal(info.height,12000);
    assert.deepEqual(receipt.samples,colors,'full PNG dimensions must not substitute for distinct painted document pixels');
    // Every row, including tile seams and the bottom-clamped final viewport.
    for (let y=0;y<12000;y++) {
      const offset=(y*info.width+50)*info.channels;
      assert.deepEqual(Array.from(data.subarray(offset,offset+3)),colors[Math.floor(y/400)],`pixel row ${y}`);
    }
    assert.equal(receipt.scroll,157);
    receipt.pass = true;
  } catch (error) {
    receipt.pass = false;
    receipt.error = String(error);
  } finally {
    if (window && !window.isDestroyed()) window.destroy();
    fs.writeFileSync(path.join(output,'receipt.json'),JSON.stringify(receipt,null,2));
    console.log(JSON.stringify({pass:receipt.pass,pid:receipt.pid,scroll:receipt.scroll,error:receipt.error}));
    app.exit(receipt.pass ? 0 : 1);
  }
});
