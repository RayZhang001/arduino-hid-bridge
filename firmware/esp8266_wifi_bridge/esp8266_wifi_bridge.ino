#include <ESP8266WiFi.h>
#include <ESP8266WebServer.h>
#include <WebSocketsServer.h>
#include <EEPROM.h>

// NodeMCU V3 (ESP-12F / ESP8266) Wi-Fi <-> UART bridge for Pro Micro HID Bridge.
// Wiring (single-cable USB power from Pro Micro):
//   Pro Micro RAW (~4.55V) -> NodeMCU VIN (bypasses 48MD LDO; VCC measured 4.33-4.39V)
//   Pro Micro GND          -> NodeMCU G
//   Pro Micro RX1 (D0) <- NodeMCU D8 (GPIO15, Serial.swap() TX, 3.3V direct)
//   Pro Micro TX0 (D1) -> 1kΩ -> NodeMCU D7 (GPIO13, Serial.swap() RX) -> 1kΩ + 1kΩ -> G

static const unsigned long UART_BAUD = 19200;
static const uint16_t HTTP_PORT = 80;
static const uint16_t WS_PORT = 81;
static const uint16_t TCP_PORT = 2323;
static const char* AP_PASS = "hidbridge";  // WPA2-PSK (min 8 chars)
static const unsigned long STA_CONNECT_TIMEOUT_MS = 25000;
static const uint32_t EEPROM_MAGIC = 0x48494431;  // "HID1"
static const size_t EEPROM_SIZE = 160;

struct WifiConfig {
  uint32_t magic;
  char ssid[33];
  char pass[65];
};

ESP8266WebServer server(HTTP_PORT);
WebSocketsServer wsServer(WS_PORT);
WiFiServer tcpServer(TCP_PORT);
WiFiClient tcpClient;

WifiConfig cfg;
String apSsid;
bool staConnected = false;
wl_status_t lastStaStatus = WL_IDLE_STATUS;
unsigned long ledOffAt = 0;

static const char* staStatusName(wl_status_t s) {
  switch (s) {
    case WL_IDLE_STATUS: return "WL_IDLE_STATUS";
    case WL_NO_SSID_AVAIL: return "WL_NO_SSID_AVAIL";
    case WL_SCAN_COMPLETED: return "WL_SCAN_COMPLETED";
    case WL_CONNECTED: return "WL_CONNECTED";
    case WL_CONNECT_FAILED: return "WL_CONNECT_FAILED";
    case WL_CONNECTION_LOST: return "WL_CONNECTION_LOST";
    case WL_WRONG_PASSWORD: return "WL_WRONG_PASSWORD";
    case WL_DISCONNECTED: return "WL_DISCONNECTED";
    default: return "UNKNOWN";
  }
}

static const char* encTypeName(uint8_t t) {
  switch (t) {
    case ENC_TYPE_NONE: return "OPEN";
    case ENC_TYPE_WEP: return "WEP";
    case ENC_TYPE_TKIP: return "WPA_TKIP";
    case ENC_TYPE_CCMP: return "WPA2_CCMP";
    case ENC_TYPE_AUTO: return "WPA_WPA2_AUTO";
    default: return "OTHER";
  }
}

static void blinkLed(uint8_t times = 1, uint16_t ms = 35) {
  for (uint8_t i = 0; i < times; i++) {
    digitalWrite(LED_BUILTIN, LOW);
    delay(ms);
    digitalWrite(LED_BUILTIN, HIGH);
    if (i + 1 < times) delay(ms);
  }
}

static void pulseLed(uint16_t ms = 20) {
  digitalWrite(LED_BUILTIN, LOW);
  ledOffAt = millis() + ms;
}

static void loadConfig() {
  EEPROM.begin(EEPROM_SIZE);
  EEPROM.get(0, cfg);
  if (cfg.magic != EEPROM_MAGIC) {
    memset(&cfg, 0, sizeof(cfg));
    cfg.magic = EEPROM_MAGIC;
  }
  cfg.ssid[32] = '\0';
  cfg.pass[64] = '\0';
}

static void saveConfig(const String& ssid, const String& pass) {
  memset(&cfg, 0, sizeof(cfg));
  cfg.magic = EEPROM_MAGIC;
  strncpy(cfg.ssid, ssid.c_str(), 32);
  strncpy(cfg.pass, pass.c_str(), 64);
  EEPROM.put(0, cfg);
  EEPROM.commit();
}

static void flushUartRx() {
  while (Serial.available()) {
    Serial.read();
  }
}

static String sendUartCommand(const String& line, unsigned long timeoutMs = 2000) {
  flushUartRx();
  Serial.print(line);
  Serial.print('\n');
  Serial.flush();
  pulseLed(20);  // Non-blocking: turned off in loop()

  String reply;
  unsigned long start = millis();
  while (millis() - start < timeoutMs) {
    while (Serial.available()) {
      char c = static_cast<char>(Serial.read());
      if (c == '\r') continue;
      if (c == '\n') {
        reply.trim();
        if (reply.length() > 0) return reply;
      } else if (reply.length() < 256) {
        reply += c;
      }
    }
    yield();
  }
  reply.trim();
  return reply.length() > 0 ? reply : "TIMEOUT";
}

static void startWifi() {
  char suffix[5];
  snprintf(suffix, sizeof(suffix), "%04X", static_cast<uint16_t>(ESP.getChipId() & 0xFFFF));
  apSsid = String("HID-Bridge-") + suffix;

  WiFi.persistent(false);
  WiFi.setSleepMode(WIFI_NONE_SLEEP);
  if (strlen(cfg.ssid) > 0) {
    Serial.printf("[WIFI] Saved SSID='%s' pass_len=%u\n", cfg.ssid, static_cast<unsigned>(strlen(cfg.pass)));
    WiFi.mode(WIFI_STA);
    WiFi.begin(cfg.ssid, cfg.pass);
    unsigned long start = millis();
    wl_status_t prev = WL_IDLE_STATUS;
    while (WiFi.status() != WL_CONNECTED && millis() - start < STA_CONNECT_TIMEOUT_MS) {
      wl_status_t cur = WiFi.status();
      if (cur != prev) {
        Serial.printf("[WIFI] status=%d (%s) at %lums\n", cur, staStatusName(cur), millis() - start);
        prev = cur;
      }
      delay(200);
      yield();
    }
    lastStaStatus = WiFi.status();
    staConnected = (lastStaStatus == WL_CONNECTED);
    Serial.printf("[WIFI] Final status=%d (%s)\n", lastStaStatus, staStatusName(lastStaStatus));
  } else {
    Serial.println("[WIFI] No saved SSID in EEPROM; starting AP only");
  }

  if (staConnected) {
    Serial.printf("[WIFI] Connected! IP=%s\n", WiFi.localIP().toString().c_str());
    blinkLed(2, 60);
  } else {
    WiFi.mode(WIFI_AP);
    WiFi.softAP(apSsid.c_str(), AP_PASS);
    Serial.printf("[WIFI] Fallback AP='%s' IP=%s\n", apSsid.c_str(), WiFi.softAPIP().toString().c_str());
    blinkLed(3, 60);
  }
}

static const char INDEX_HTML[] PROGMEM = R"rawliteral(<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1,maximum-scale=1,user-scalable=no">
<title>HID Bridge</title>
<style>
  *{box-sizing:border-box;-webkit-tap-highlight-color:transparent}
  body{margin:0;padding:12px;background:#0b1120;color:#e2e8f0;font-family:system-ui,-apple-system,sans-serif;font-size:15px}
  h1{margin:0 0 8px;font-size:18px;display:flex;align-items:center;justify-content:space-between}
  .pill{font-size:12px;padding:3px 8px;border-radius:999px;background:#1e293b;color:#38bdf8;font-family:monospace}
  .card{background:#111827;border:1px solid #1f2937;border-radius:10px;padding:10px;margin-bottom:10px}
  .row{display:flex;gap:8px;margin-bottom:8px}
  .row:last-child{margin-bottom:0}
  input,textarea{width:100%;background:#0f172a;color:#f8fafc;border:1px solid #334155;border-radius:8px;padding:10px;font-size:15px;font-family:monospace}
  button{flex:1;background:#1e293b;color:#f1f5f9;border:1px solid #334155;border-radius:8px;padding:11px 6px;font-size:13px;font-weight:600;cursor:pointer;touch-action:manipulation}
  button:active{background:#0284c7;border-color:#38bdf8}
  button.pri{background:#0369a1;border-color:#38bdf8}
  button.warn{background:#7c2d12;border-color:#f97316}
  .grid{display:grid;grid-template-columns:repeat(4,1fr);gap:6px}
  .grid6{display:grid;grid-template-columns:repeat(6,1fr);gap:5px}
  .grid6 button{padding:9px 2px;font-size:12px}
  #log{font-family:monospace;font-size:12px;color:#94a3b8;min-height:18px;word-break:break-all}
  details summary{cursor:pointer;font-size:13px;color:#94a3b8;font-weight:600}
</style>
</head>
<body>
<h1><span>HID Bridge</span><span id="st" class="pill">...</span></h1>

<div class="card">
  <div class="row">
    <input id="txt" type="text" placeholder="Type text to send..." autocomplete="off" autocorrect="off" autocapitalize="off" spellcheck="false">
  </div>
  <div class="row">
    <button class="pri" onclick="sendText(false)">Send</button>
    <button class="pri" onclick="sendText(true)">Send + Enter</button>
    <button onclick="sendCmd('PING')">PING</button>
  </div>
  <div id="log">Ready</div>
</div>

<div class="card">
  <div class="grid" style="margin-bottom:6px">
    <button onclick="k('ESC')">ESC</button>
    <button onclick="k('TAB')">TAB</button>
    <button onclick="k('BACKSPACE')">BKSP</button>
    <button onclick="k('DELETE')">DEL</button>
    <button onclick="k('HOME')">HOME</button>
    <button onclick="k('UP')">&#9650;</button>
    <button onclick="k('END')">END</button>
    <button onclick="k('PAGEUP')">PGUP</button>
    <button onclick="k('LEFT')">&#9664;</button>
    <button onclick="k('DOWN')">&#9660;</button>
    <button onclick="k('RIGHT')">&#9654;</button>
    <button onclick="k('PAGEDOWN')">PGDN</button>
  </div>
  <div class="row">
    <button onclick="k('SPACE')">SPACE</button>
    <button class="pri" onclick="k('ENTER')">ENTER</button>
  </div>
</div>

<div class="card">
  <div class="grid6" style="margin-bottom:6px">
    <button onclick="k('F1')">F1</button><button onclick="k('F2')">F2</button><button onclick="k('F3')">F3</button>
    <button onclick="k('F4')">F4</button><button onclick="k('F5')">F5</button><button onclick="k('F6')">F6</button>
    <button onclick="k('F7')">F7</button><button onclick="k('F8')">F8</button><button onclick="k('F9')">F9</button>
    <button onclick="k('F10')">F10</button><button onclick="k('F11')">F11</button><button onclick="k('F12')">F12</button>
  </div>
  <div class="grid">
    <button onclick="c('CTRL+SHIFT+ESC')">TaskMgr</button>
    <button onclick="c('WIN+R')">Win+R</button>
    <button onclick="c('ALT+TAB')">Alt+Tab</button>
    <button onclick="c('ALT+F4')">Alt+F4</button>
    <button onclick="c('CTRL+C')">Ctrl+C</button>
    <button onclick="c('CTRL+V')">Ctrl+V</button>
    <button onclick="c('CTRL+Z')">Ctrl+Z</button>
    <button class="warn" onclick="c('CTRL+ALT+DEL')">C+A+Del</button>
  </div>
</div>

<div class="card">
  <details>
    <summary>Wi-Fi Settings (2.4 GHz WPA2) · TCP :2323</summary>
    <div style="margin-top:8px">
      <div class="row"><input id="ws" type="text" placeholder="2.4 GHz SSID (blank = AP only)"></div>
      <div class="row"><input id="wp" type="password" placeholder="Password"></div>
      <div class="row"><button class="pri" onclick="saveWifi()">Save &amp; Reboot</button></div>
    </div>
  </details>
</div>

<script>
const log=m=>document.getElementById('log').textContent=m;
let ws=null,wsOpen=false,pending=[];
function connectWs(){
  try{
    ws=new WebSocket('ws://'+location.hostname+':81/');
    ws.onopen=()=>{wsOpen=true;document.getElementById('st').style.color='#4ade80';};
    ws.onclose=()=>{wsOpen=false;document.getElementById('st').style.color='#38bdf8';setTimeout(connectWs,1500);};
    ws.onmessage=ev=>{const fn=pending.shift();if(fn)fn(ev.data.trim());else log('< '+ev.data.trim());};
  }catch(e){}
}
connectWs();
async function sendCmd(line){
  log('> '+line);
  if(wsOpen && ws && ws.readyState===1){
    return new Promise(resolve=>{
      const timer=setTimeout(()=>{pending=pending.filter(f=>f!==done);log('> '+line+'  |  < TIMEOUT');resolve('TIMEOUT');},12000);
      const done=resp=>{clearTimeout(timer);log('> '+line+'  |  < '+resp);resolve(resp);};
      pending.push(done);
      ws.send(line);
    });
  }
  try{
    const r=await fetch('/cmd',{method:'POST',headers:{'Content-Type':'text/plain'},body:line});
    const t=(await r.text()).trim();
    log('> '+line+'  |  < '+t);
    return t;
  }catch(e){log('ERR: '+e);return '';}
}
const k=name=>sendCmd('KEY:'+name);
const c=spec=>sendCmd('COMBO:'+spec);
async function sendText(enter){
  const el=document.getElementById('txt'), s=el.value;
  if(!s && !enter) return;
  for(let i=0;i<s.length;i+=200){
    const res=await sendCmd('TEXT:'+s.slice(i,i+200));
    if(res!=='OK') return;
  }
  if(enter) await k('ENTER');
  el.value='';
}
async function saveWifi(){
  const s=document.getElementById('ws').value.trim();
  const p=document.getElementById('wp').value;
  await fetch('/wifi?ssid='+encodeURIComponent(s)+'&pass='+encodeURIComponent(p),{method:'POST'});
  log('Saved Wi-Fi settings. Rebooting...');
}
fetch('/status').then(r=>r.json()).then(d=>{
  document.getElementById('st').textContent=d.mode+' '+d.ip;
  if(d.sta_ssid) document.getElementById('ws').value=d.sta_ssid;
}).catch(()=>{});
</script>
</body>
</html>)rawliteral";

static void handleRoot() {
  server.send_P(200, "text/html", INDEX_HTML);
}

static void handleStatus() {
  String ip = staConnected ? WiFi.localIP().toString() : WiFi.softAPIP().toString();
  String json = String("{\"mode\":\"") + (staConnected ? "STA" : "AP") +
                "\",\"ip\":\"" + ip +
                "\",\"sta_ssid\":\"" + cfg.ssid +
                "\",\"sta_status\":" + String(lastStaStatus) +
                ",\"sta_status_name\":\"" + staStatusName(lastStaStatus) +
                "\",\"ap_ssid\":\"" + apSsid +
                "\",\"ws_port\":" + String(WS_PORT) +
                ",\"tcp_port\":" + String(TCP_PORT) + "}";
  server.send(200, "application/json", json);
}

static void handleScan() {
  int n = WiFi.scanNetworks();
  String out = "[";
  for (int i = 0; i < n; i++) {
    if (i > 0) out += ",";
    out += "{\"ssid\":\"" + WiFi.SSID(i) +
           "\",\"ch\":" + String(WiFi.channel(i)) +
           ",\"rssi\":" + String(WiFi.RSSI(i)) +
           ",\"enc\":\"" + encTypeName(WiFi.encryptionType(i)) + "\"}";
  }
  out += "]";
  server.send(200, "application/json", out);
}

static void handlePing() {
  String resp = sendUartCommand("PING", 1500);
  server.send(resp == "PONG" ? 200 : 504, "text/plain", resp);
}

static void handleCmd() {
  String line = server.hasArg("line") ? server.arg("line") : server.arg("plain");
  line.replace("\r", "");
  line.replace("\n", "");
  line.trim();
  if (line.length() == 0) {
    server.send(400, "text/plain", "ERR:EMPTY");
    return;
  }
  unsigned long timeout = line.startsWith("TEXT:") || line.startsWith("B64:") ? 12000 : 2000;
  String resp = sendUartCommand(line, timeout);
  server.send(resp == "TIMEOUT" ? 504 : 200, "text/plain", resp);
}

static void handleWifi() {
  String ssid = server.arg("ssid");
  String pass = server.arg("pass");
  saveConfig(ssid, pass);
  server.send(200, "text/plain", "OK:REBOOTING");
  delay(400);
  ESP.restart();
}

static void onWsEvent(uint8_t num, WStype_t type, uint8_t* payload, size_t length) {
  if (type != WStype_TEXT || length == 0) return;
  String line;
  line.reserve(length);
  for (size_t i = 0; i < length; i++) {
    char ch = static_cast<char>(payload[i]);
    if (ch != '\r' && ch != '\n') line += ch;
  }
  line.trim();
  if (line.length() == 0) {
    wsServer.sendTXT(num, "ERR:EMPTY");
    return;
  }
  unsigned long timeout = line.startsWith("TEXT:") || line.startsWith("B64:") ? 12000 : 2000;
  String resp = sendUartCommand(line, timeout);
  wsServer.sendTXT(num, resp);
}

static void pumpTcpBridge() {
  if (tcpServer.hasClient()) {
    WiFiClient incoming = tcpServer.accept();
    if (!tcpClient || !tcpClient.connected()) {
      tcpClient = incoming;
    } else {
      incoming.stop();
    }
  }
  if (tcpClient && tcpClient.connected()) {
    uint8_t buf[128];
    int avail = tcpClient.available();
    if (avail > 0) {
      int n = tcpClient.read(buf, min(avail, static_cast<int>(sizeof(buf))));
      if (n > 0) Serial.write(buf, n);
    }
    int rlen = 0;
    while (Serial.available() > 0 && rlen < static_cast<int>(sizeof(buf))) {
      buf[rlen++] = static_cast<uint8_t>(Serial.read());
    }
    if (rlen > 0) {
      tcpClient.write(buf, rlen);
    }
  }
}

void setup() {
  pinMode(LED_BUILTIN, OUTPUT);
  digitalWrite(LED_BUILTIN, HIGH);

  // Run Wi-Fi connect diagnostics on CH340G UART0 (GPIO1/GPIO3) BEFORE swapping
  // to D8/D7 so Pro Micro never sees boot/diagnostic text.
  Serial.begin(115200);
  delay(200);
  Serial.println();
  Serial.println("[BOOT] esp8266_wifi_bridge starting");
  loadConfig();
  startWifi();
  Serial.println("[BOOT] Swapping UART0 to D8(TX)/D7(RX) @ 19200 for Pro Micro");
  Serial.flush();
  Serial.end();
  Serial.begin(UART_BAUD);
  Serial.swap();

  server.on("/", HTTP_GET, handleRoot);
  server.on("/status", HTTP_GET, handleStatus);
  server.on("/scan", HTTP_GET, handleScan);
  server.on("/ping", HTTP_GET, handlePing);
  server.on("/cmd", HTTP_GET, handleCmd);
  server.on("/cmd", HTTP_POST, handleCmd);
  server.on("/wifi", HTTP_POST, handleWifi);
  server.begin();

  wsServer.begin();
  wsServer.onEvent(onWsEvent);

  tcpServer.begin();
  tcpServer.setNoDelay(true);
}

void loop() {
  server.handleClient();
  wsServer.loop();
  pumpTcpBridge();
  if (ledOffAt != 0 && static_cast<long>(millis() - ledOffAt) >= 0) {
    digitalWrite(LED_BUILTIN, HIGH);
    ledOffAt = 0;
  }
}
