// Plasti Manaus WhatsApp: mantém os celulares dos vendedores conectados (como o WhatsApp Web) e repassa as
// mensagens para o sistema. Escuta só em 127.0.0.1; toda chamada exige o WA_TOKEN do .env.
import http from 'node:http';
import fs from 'node:fs';
import path from 'node:path';
import crypto from 'node:crypto';
import { fileURLToPath } from 'node:url';
import pino from 'pino';
import QRCode from 'qrcode';
import makeWASocket, {
  Browsers, DisconnectReason, fetchLatestBaileysVersion, getContentType, isLidUser, isPnUser,
  jidNormalizedUser, makeCacheableSignalKeyStore, normalizeMessageContent, useMultiFileAuthState,
} from 'baileys';

const DIR = path.dirname(fileURLToPath(import.meta.url));
const ENV_FILE = process.env.ENV_FILE || path.join(DIR, '..', '.env');
const env = {};
try {
  for (const l of fs.readFileSync(ENV_FILE, 'utf8').split('\n')) {
    const i = l.indexOf('=');
    if (i > 0 && !l.trim().startsWith('#')) env[l.slice(0, i).trim()] = l.slice(i + 1).trim();
  }
} catch { /* sem .env */ }
const TOKEN = process.env.WA_TOKEN || env.WA_TOKEN;
const PORT = Number(process.env.WA_PORT || env.WA_PORT || 3010);
const HOOK = process.env.WA_HOOK || env.WA_HOOK || 'http://127.0.0.1:8001/whatsapp/hook/';
const AUTH = path.join(DIR, 'auth');
const POR_MINUTO = Number(env.WA_LIMITE_MIN || 20); // limite de envios por minuto por celular
if (!TOKEN || TOKEN.length < 20) { console.error('WA_TOKEN ausente ou curto no .env'); process.exit(1); }
fs.mkdirSync(AUTH, { recursive: true, mode: 0o700 });

const log = pino({ level: env.WA_LOG || 'warn' });
const sessoes = new Map(); // id -> {sock, status, qr, me, parar, tentativas, envios[]}
const okId = id => /^[a-z0-9._-]{1,40}$/i.test(id || '');

// ------------------------------------------------------------ repasse ao sistema
const fila = [];
let enviando = false;
async function avisar(dados) {
  fila.push(dados);
  if (fila.length > 5000) fila.splice(0, fila.length - 5000);
  if (enviando) return;
  enviando = true;
  try {
    while (fila.length) {
      try {
        const r = await fetch(HOOK, { method: 'POST', headers: { 'content-type': 'application/json', 'x-token': TOKEN },
                                      body: JSON.stringify(fila[0]), signal: AbortSignal.timeout(15000) });
        if (!r.ok) throw new Error('hook ' + r.status);
        fila.shift();
      } catch (e) {
        log.warn({ err: String(e) }, 'sistema indisponível, tento de novo em 10s');
        await new Promise(r => setTimeout(r, 10000));
      }
    }
  } finally { enviando = false; }
}

// ------------------------------------------------------------ mensagens
const num = v => (v && typeof v === 'object' && 'low' in v) ? (v.low >>> 0) + v.high * 4294967296 : Number(v || 0);
const digitos = jid => (jid || '').split('@')[0].split(':')[0].replace(/\D/g, '');

function conteudo(m) {
  const c = normalizeMessageContent(m.message);
  const t = getContentType(c);
  if (!c || !t) return null;
  const x = c[t] || {};
  switch (t) {
    case 'conversation': return ['texto', c.conversation];
    case 'extendedTextMessage': return ['texto', x.text];
    case 'imageMessage': return ['imagem', x.caption || ''];
    case 'videoMessage': return ['video', x.caption || ''];
    case 'audioMessage': return ['audio', ''];
    case 'documentMessage': case 'documentWithCaptionMessage': return ['documento', x.fileName || x.caption || ''];
    case 'stickerMessage': return ['figurinha', ''];
    case 'locationMessage': case 'liveLocationMessage': return ['local', x.name || x.address || ''];
    case 'contactMessage': return ['contato', x.displayName || ''];
    case 'contactsArrayMessage': return ['contato', x.displayName || ''];
    case 'buttonsResponseMessage': return ['texto', x.selectedDisplayText || ''];
    case 'listResponseMessage': return ['texto', x.title || ''];
    case 'templateButtonReplyMessage': return ['texto', x.selectedDisplayText || ''];
    case 'pollCreationMessage': case 'pollCreationMessageV3': return ['enquete', x.name || ''];
    case 'protocolMessage': case 'reactionMessage': case 'senderKeyDistributionMessage': case 'pollUpdateMessage':
      return null;
    default: return ['outro', ''];
  }
}

async function converter(s, m) {
  const k = m.key || {};
  let jid = k.remoteJid || '';
  if (!jid || jid.endsWith('@g.us') || jid.endsWith('@broadcast') || jid.endsWith('@newsletter')) return null; // só conversas 1:1
  const c = conteudo(m);
  if (!c) return null;
  let pn = null;
  if (isPnUser(jid)) pn = jid;
  else if (isLidUser(jid)) {
    pn = (k.remoteJidAlt && isPnUser(k.remoteJidAlt)) ? k.remoteJidAlt : null;
    if (!pn) { try { pn = await s.sock.signalRepository.lidMapping.getPNForLID(jid); } catch { pn = null; } }
  }
  // a conversa é identificada pelo número quando ele é conhecido (o mesmo cliente pode chegar como LID ou número)
  const chave = pn ? jidNormalizedUser(pn) : jid;
  return { id: k.id, jid: chave, lid: isLidUser(jid) ? jid : null, fone: pn ? digitos(pn) : null,
           from_me: !!k.fromMe, ts: num(m.messageTimestamp) || Math.floor(Date.now() / 1000),
           nome: k.fromMe ? null : (m.pushName || null), tipo: c[0], texto: (c[1] || '').slice(0, 4000) };
}

async function repassar(id, lista) {
  const s = sessoes.get(id);
  if (!s) return;
  const out = [];
  for (const m of lista) {
    try { const x = await converter(s, m); if (x && x.id) out.push(x); } catch (e) { log.warn({ err: String(e) }, 'mensagem ignorada'); }
  }
  for (let i = 0; i < out.length; i += 200) avisar({ tipo: 'msgs', sessao: id, msgs: out.slice(i, i + 200) });
}

// ------------------------------------------------------------ sessões
let versao = null;
async function iniciar(id) {
  let s = sessoes.get(id);
  if (s && s.sock && ['conectado', 'qr', 'conectando'].includes(s.status)) return s;
  s = s || { status: 'conectando', qr: null, me: null, tentativas: 0, envios: [] };
  s.parar = false; s.status = 'conectando'; s.qr = null;
  sessoes.set(id, s);
  const pasta = path.join(AUTH, id);
  fs.mkdirSync(pasta, { recursive: true, mode: 0o700 });
  const { state, saveCreds } = await useMultiFileAuthState(pasta);
  if (!versao) {
    try { versao = (await fetchLatestBaileysVersion()).version; } catch { versao = undefined; }
  }
  const sock = makeWASocket({
    version: versao, logger: log, browser: Browsers.ubuntu('Plasti Manaus Vendas'),
    auth: { creds: state.creds, keys: makeCacheableSignalKeyStore(state.keys, log) },
    markOnlineOnConnect: false, syncFullHistory: false, generateHighQualityLinkPreview: false,
    getMessage: async () => undefined,
  });
  s.sock = sock;
  let qrs = 0;
  sock.ev.on('creds.update', saveCreds);
  sock.ev.on('connection.update', u => {
    if (u.qr) {
      qrs += 1;
      if (qrs > 6 && !state.creds.registered) { // ninguém leu o QR em ~2 minutos: para e espera novo pedido
        s.parar = true; s.status = 'desconectado'; s.qr = null; try { sock.end(undefined); } catch {}
        return;
      }
      s.status = 'qr'; s.qr = u.qr;
    }
    if (u.connection === 'open') {
      s.status = 'conectado'; s.qr = null; s.tentativas = 0;
      s.me = { fone: digitos(sock.user?.id), nome: sock.user?.name || sock.user?.notify || null };
      avisar({ tipo: 'status', sessao: id, status: 'conectado', me: s.me });
    }
    if (u.connection === 'close') {
      const cod = u.lastDisconnect?.error?.output?.statusCode;
      if (s.sock !== sock) return; // já existe outra conexão desta sessão
      s.sock = null;
      if (cod === DisconnectReason.loggedOut || cod === DisconnectReason.forbidden) {
        fs.rmSync(pasta, { recursive: true, force: true });
        s.status = 'desconectado'; s.qr = null; s.me = null;
        avisar({ tipo: 'status', sessao: id, status: 'desconectado', motivo: 'O celular saiu da conexão (aparelho desconectado).' });
        return;
      }
      if (cod === DisconnectReason.connectionReplaced) {
        s.status = 'desconectado';
        avisar({ tipo: 'status', sessao: id, status: 'desconectado', motivo: 'Este número foi aberto em outro lugar.' });
        return;
      }
      if (s.parar) { s.status = 'desconectado'; return; }
      s.status = 'conectando';
      s.tentativas += 1;
      const espera = Math.min(60000, 2000 * 2 ** Math.min(s.tentativas, 5));
      setTimeout(() => { if (!s.parar) iniciar(id).catch(e => log.error(e)); }, espera);
    }
  });
  sock.ev.on('messages.upsert', ({ messages }) => repassar(id, messages));
  sock.ev.on('messaging-history.set', ({ messages }) => repassar(id, messages || []));
  return s;
}

async function sair(id) {
  const s = sessoes.get(id);
  if (s) {
    s.parar = true;
    try { if (s.sock && s.status === 'conectado') await s.sock.logout(); } catch {}
    try { s.sock?.end(undefined); } catch {}
    s.sock = null; s.status = 'desconectado'; s.qr = null; s.me = null;
  }
  fs.rmSync(path.join(AUTH, id), { recursive: true, force: true });
}

async function enviar(id, para, texto, arq) {
  const s = sessoes.get(id);
  if (!s || s.status !== 'conectado' || !s.sock) throw Object.assign(new Error('Celular não conectado.'), { code: 409 });
  const agora = Date.now();
  s.envios = s.envios.filter(t => agora - t < 60000);
  if (s.envios.length >= POR_MINUTO) throw Object.assign(new Error('Muitas mensagens seguidas. Espere um minuto.'), { code: 429 });
  let jid = String(para || '');
  if (!jid.includes('@')) {
    let d = jid.replace(/\D/g, '');
    if (d.length >= 10 && d.length <= 11) d = '55' + d;
    if (d.length < 12 || d.length > 13) throw Object.assign(new Error('Telefone inválido.'), { code: 400 });
    const [r] = await s.sock.onWhatsApp(d + '@s.whatsapp.net'); // resolve o nono dígito
    if (!r?.exists) throw Object.assign(new Error('Este número não tem WhatsApp.'), { code: 404 });
    jid = r.jid;
  }
  // com arquivo (orçamento em PDF ou imagem): manda como documento ou foto, com o texto na legenda
  let conteudo = { text: String(texto).slice(0, 4000) };
  if (arq && arq.base64) {
    const buf = Buffer.from(String(arq.base64), 'base64');
    if (!buf.length || buf.length > 6 * 1024 * 1024) throw Object.assign(new Error('Arquivo vazio ou grande demais.'), { code: 400 });
    const mime = String(arq.mime || 'application/pdf');
    const legenda = String(texto || '').slice(0, 1000);
    conteudo = mime.startsWith('image/') ? { image: buf, mimetype: mime, caption: legenda }
                                         : { document: buf, mimetype: mime, fileName: String(arq.nome || 'documento.pdf').slice(0, 80), caption: legenda };
  }
  const m = await s.sock.sendMessage(jid, conteudo);
  s.envios.push(agora);
  const x = await converter(s, m);
  return x || { id: m?.key?.id, jid, from_me: true, ts: Math.floor(agora / 1000), tipo: arq && arq.base64 ? 'documento' : 'texto', texto };
}

// ------------------------------------------------------------ API local
const resp = (res, cod, obj) => { res.writeHead(cod, { 'content-type': 'application/json' }); res.end(JSON.stringify(obj)); };
const imagens = new Map(); // qr -> data URL (cache)
async function estado(id, s) {
  const qr = s?.qr || null;
  let img = null;
  if (qr) {
    img = imagens.get(qr);
    if (!img) { img = await QRCode.toDataURL(qr, { margin: 1, width: 300, errorCorrectionLevel: 'L' }); imagens.clear(); imagens.set(qr, img); }
  }
  return { id, status: s?.status || 'desconectado', qr, qr_img: img, me: s?.me || null };
}

http.createServer(async (req, res) => {
  try {
    const t = String(req.headers['x-token'] || '');
    if (t.length !== TOKEN.length || !crypto.timingSafeEqual(Buffer.from(t), Buffer.from(TOKEN))) return resp(res, 401, { erro: 'token' });
    let corpo = '';
    for await (const ch of req) { corpo += ch; if (corpo.length > 9000000) return resp(res, 413, { erro: 'grande' }); }
    const dados = corpo ? JSON.parse(corpo) : {};
    const [, a, id, acao] = (req.url.split('?')[0]).split('/');
    if (a !== 's') return resp(res, 404, { erro: 'rota' });
    if (!id && req.method === 'GET') return resp(res, 200, { sessoes: [...sessoes].map(([k, s]) => ({ id: k, status: s.status, me: s.me })) });
    if (!okId(id)) return resp(res, 400, { erro: 'sessão inválida' });
    if (req.method === 'GET' && !acao) return resp(res, 200, await estado(id, sessoes.get(id)));
    if (req.method === 'POST' && acao === 'iniciar') { const s = await iniciar(id); return resp(res, 200, await estado(id, s)); }
    if (req.method === 'POST' && acao === 'sair') { await sair(id); return resp(res, 200, { ok: true }); }
    if (req.method === 'POST' && acao === 'enviar') return resp(res, 200, await enviar(id, dados.para, dados.texto || '', dados.arquivo ? { base64: dados.arquivo, nome: dados.nome, mime: dados.mime } : null));
    return resp(res, 404, { erro: 'rota' });
  } catch (e) {
    return resp(res, e.code && e.code >= 400 && e.code < 600 ? e.code : 500, { erro: e.message || String(e) });
  }
}).listen(PORT, '127.0.0.1', () => console.log('plastimanaus-whats ouvindo em 127.0.0.1:' + PORT));

// religa os celulares que já estavam conectados
for (const id of fs.readdirSync(AUTH)) {
  if (okId(id) && fs.existsSync(path.join(AUTH, id, 'creds.json'))) iniciar(id).catch(e => log.error(e));
}
for (const sig of ['SIGINT', 'SIGTERM']) process.on(sig, () => { for (const s of sessoes.values()) { try { s.sock?.end(undefined); } catch {} } process.exit(0); });
