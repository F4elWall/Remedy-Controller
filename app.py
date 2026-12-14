import os, io, re, csv, json, time, glob, threading, unicodedata, sqlite3, smtplib, urllib.parse, urllib.request, urllib.error
from concurrent.futures import ThreadPoolExecutor
from queue import Queue
from datetime import datetime, date, timedelta
from email.message import EmailMessage
from html import escape
from flask import Flask, request, jsonify, send_from_directory
from apscheduler.schedulers.background import BackgroundScheduler
from dotenv import load_dotenv
load_dotenv()
E = os.environ.get
LIMITE = float(E("LIMITE_DIAS", 5))
CSV = "dados/medicamentos.csv"
CSV_URL = "https://dados.anvisa.gov.br/dados/DADOS_ABERTOS_MEDICAMENTOS.csv"
app = Flask(__name__, static_folder="static")
os.makedirs("static/fotos", exist_ok=True); os.makedirs("dados", exist_ok=True)

def telegram_chat_ids():
    ids = [x.strip() for x in E("TELEGRAM_CHAT_IDS", "").split(",") if x.strip()]
    if not ids and E("TELEGRAM_CHAT_ID"):
        ids = [E("TELEGRAM_CHAT_ID").strip()]
    return list(dict.fromkeys(ids))

def db():
    c = sqlite3.connect("remedios.db", timeout=30); c.row_factory = sqlite3.Row
    c.execute("PRAGMA foreign_keys=ON"); return c

with db() as c:
    c.execute("PRAGMA journal_mode=WAL")
    c.executescript("""
CREATE TABLE IF NOT EXISTS pessoas(id INTEGER PRIMARY KEY, nome TEXT);
CREATE TABLE IF NOT EXISTS meds(id INTEGER PRIMARY KEY, pessoa_id INTEGER REFERENCES pessoas(id) ON DELETE CASCADE,
  nome TEXT, mg TEXT, comp_por_caixa INTEGER, estoque REAL DEFAULT 0, dose REAL DEFAULT 1, horarios TEXT DEFAULT '',
  inicio TEXT, duracao_dias INTEGER, ativo INTEGER DEFAULT 1, criado_em TEXT, posologia_desde TEXT, foto TEXT);
CREATE TABLE IF NOT EXISTS doses(id INTEGER PRIMARY KEY, med_id INTEGER REFERENCES meds(id) ON DELETE CASCADE,
  quando TEXT, qtd REAL, status TEXT DEFAULT 'tomada', UNIQUE(med_id, quando));
CREATE TABLE IF NOT EXISTS avisos(pessoa_id INTEGER, quando TEXT, PRIMARY KEY(pessoa_id, quando));
CREATE TABLE IF NOT EXISTS avisos_telegram(pessoa_id INTEGER, quando TEXT, chat_id TEXT,
  PRIMARY KEY(pessoa_id, quando, chat_id));
CREATE TABLE IF NOT EXISTS avisos_telegram_msgs(pessoa_id INTEGER, quando TEXT, chat_id TEXT, message_id INTEGER,
  PRIMARY KEY(pessoa_id, quando, chat_id));
CREATE TABLE IF NOT EXISTS telegram_lembrete_msgs(pessoa_id INTEGER, quando TEXT, chat_id TEXT, message_id INTEGER,
  PRIMARY KEY(pessoa_id, quando, chat_id, message_id));
CREATE TABLE IF NOT EXISTS telegram_lembrete_estado(pessoa_id INTEGER, quando TEXT, primeiro_em TEXT, respondido INTEGER DEFAULT 0,
  PRIMARY KEY(pessoa_id, quando));
CREATE TABLE IF NOT EXISTS estado(chave TEXT PRIMARY KEY, valor TEXT);
CREATE TABLE IF NOT EXISTS catalogo(nome TEXT, principio TEXT, nome_n TEXT, principio_n TEXT);""")
    for chat_id in telegram_chat_ids():
        c.execute("""INSERT OR IGNORE INTO avisos_telegram(pessoa_id,quando,chat_id)
            SELECT pessoa_id,quando,? FROM avisos""", (chat_id,))
    if "nome_n" not in [r[1] for r in c.execute("PRAGMA table_info(catalogo)")]:  # catálogo antigo: recria (é só cache)
        c.execute("DROP TABLE catalogo"); c.execute("CREATE TABLE catalogo(nome TEXT, principio TEXT, nome_n TEXT, principio_n TEXT)")
    cols = [r[1] for r in c.execute("PRAGMA table_info(meds)")]
    for col in ("mg TEXT", "posologia_desde TEXT", "foto TEXT", "unidade TEXT DEFAULT 'comprimido'",
                "dias_frasco INTEGER", "frasco_desde TEXT", "acabando INTEGER DEFAULT 0"):
        if col.split()[0] not in cols: c.execute(f"ALTER TABLE meds ADD COLUMN {col}")

def norm(s): return "".join(ch for ch in unicodedata.normalize("NFD", s.lower()) if unicodedata.category(ch) != "Mn")

def horas(m): return [h.strip() for h in (m["horarios"] or "").split(",") if h.strip()]
def fim_trat(m): return datetime.fromisoformat(m["inicio"]) + timedelta(days=m["duracao_dias"]) if m["duracao_dias"] else None
def com_mg(m):
    mg = (m.get("mg") or "").strip()  # "50" vira "50 mg"; "0,5%" fica como está
    return m["nome"] + (" " + mg + (" mg" if re.fullmatch(r"[\d.,/ ]+", mg) else "") if mg else "")

def processar():
    """Desconta cada dose cujo horário já passou (recupera as perdidas se o PC ficou desligado)."""
    agora = datetime.now()
    with db() as c:
        for m in c.execute("SELECT * FROM meds WHERE ativo=1").fetchall():
            fim = fim_trat(m)
            if fim and agora >= fim: c.execute("UPDATE meds SET ativo=0 WHERE id=?", (m["id"],))
            if not horas(m): continue
            ini = max(datetime.fromisoformat(m["posologia_desde"] or m["criado_em"]), datetime.fromisoformat(m["inicio"]))
            d = ini.date()
            while d <= agora.date():
                for h in horas(m):
                    q = datetime.combine(d, datetime.strptime(h, "%H:%M").time())
                    if q < ini or q > agora or (fim and q >= fim): continue
                    r = c.execute("INSERT OR IGNORE INTO doses(med_id,quando,qtd) VALUES(?,?,?)",
                                  (m["id"], q.isoformat(timespec="minutes"), m["dose"]))
                    if r.rowcount and m["unidade"] != "gota": c.execute("UPDATE meds SET estoque=MAX(estoque-?,0) WHERE id=?", (m["dose"], m["id"]))
                d += timedelta(days=1)

def doses_pendentes(m, fim):
    """(dias, doses) do tratamento que ainda faltam tomar. Doses de hoje que já passaram já foram descontadas
    do estoque, então não contam. Sem posologia, conta os dias até o fim (incluindo hoje) e doses=None."""
    agora = datetime.now(); hs = horas(m)
    if not hs: return max((fim.date() - date.today()).days, 0), None
    dias, n = set(), 0
    for k in range(max((fim.date() - date.today()).days, 0) + 1):
        d = date.today() + timedelta(days=k)
        for h in hs:
            q = datetime.combine(d, datetime.strptime(h, "%H:%M").time())
            if agora < q < fim: dias.add(d); n += 1
    return len(dias), n

def resumo(m):
    m = dict(m); n = len(horas(m)); por_dia = m["dose"] * n; fim = fim_trat(m)
    m["tem_posologia"] = n > 0
    m["dias_estoque"] = round(m["estoque"] / por_dia, 1) if por_dia else None
    m["dias_trat"], doses_falta = doses_pendentes(m, fim) if fim else (None, None)
    m["precisa_ate_fim"] = doses_falta * m["dose"] if doses_falta is not None else None  # quanto ainda vai tomar até o fim
    if m.get("unidade") == "gota":  # colírio: não dá para contar gotas, então vale a duração do frasco
        m["prazo"] = True
        if m.get("frasco_desde") and m.get("dias_frasco"):
            usados = (date.today() - date.fromisoformat(m["frasco_desde"])).days
            m["dias_estoque"] = max(m["dias_frasco"] - usados, 0)
        else:
            m["dias_estoque"] = None
        d = m["dias_estoque"]
        m["comprar"] = bool(m.get("acabando")) or (d is not None and d <= LIMITE and (m["dias_trat"] is None or d < m["dias_trat"]))
        return m
    if fim and m["precisa_ate_fim"] is not None:  # tratamento com prazo: compara comprimidos com doses que faltam
        m["comprar"] = m["estoque"] < m["precisa_ate_fim"] - 1e-9
        return m
    m["comprar"] = bool(por_dia) and ((m["dias_estoque"] < m["dias_trat"]) if fim else (m["dias_estoque"] <= LIMITE))
    return m

def miniatura(caminho):
    """Foto quadrada pequena para o e-mail (usa Pillow se estiver instalado)."""
    try:
        from PIL import Image, ImageOps
        im = ImageOps.fit(Image.open(caminho).convert("RGB"), (160, 160))
        buf = io.BytesIO(); im.save(buf, "JPEG", quality=85)
        return buf.getvalue(), "jpeg"
    except Exception:
        dados = open(caminho, "rb").read()
        if len(dados) > 400_000: return None, None
        return dados, caminho.rsplit(".", 1)[-1].lower().replace("jpg", "jpeg")

def notificar(txt, html=None, imagens=None, assunto="💊 Remédios: atenção ao estoque", telegram=None):
    """Envia por e-mail (bonito, com fotos), WhatsApp e Telegram, conforme o .env."""
    try:
        if E("SMTP_USER"):
            msg = EmailMessage(); msg["Subject"] = assunto
            msg["From"], msg["To"] = E("SMTP_USER"), E("ALERTA_EMAIL"); msg.set_content(txt)
            if html:
                msg.add_alternative(html, subtype="html")
                for cid, (dados, sub) in (imagens or {}).items():
                    msg.get_payload()[1].add_related(dados, "image", sub, cid=f"<{cid}>")
            porta = int(E("SMTP_PORT", 587))
            conexao = smtplib.SMTP_SSL if porta == 465 else smtplib.SMTP  # 465 já nasce criptografada
            with conexao(E("SMTP_HOST"), porta, timeout=30) as srv:
                if porta != 465: srv.starttls()
                srv.login(E("SMTP_USER"), E("SMTP_PASS", "").replace(" ", "")); srv.send_message(msg)
    except Exception as e: print("Erro e-mail:", e)
    try:
        if E("CALLMEBOT_KEY"):
            urllib.request.urlopen("https://api.callmebot.com/whatsapp.php?" + urllib.parse.urlencode(
                {"phone": E("WHATSAPP_FONE"), "text": txt, "apikey": E("CALLMEBOT_KEY")}), timeout=20)
    except Exception as e: print("Erro WhatsApp:", e)
    try:
        destinos = telegram_chat_ids()
        if E("TELEGRAM_TOKEN") and destinos:
            mensagem = txt if telegram is None else telegram
            if mensagem:
                extra = {"parse_mode": "HTML"} if telegram else {}
                resultados = enviar_telegram_paralelo(destinos, mensagem, **extra)
                for destino, res in resultados.items():
                    if isinstance(res, Exception):
                        print(f"Erro Telegram ({destino}):", res)
    except Exception as e: print("Erro Telegram:", e)

FONTE = "font-family:'Segoe UI',Helvetica,Arial,sans-serif;"

def cartao_email(m, cid):
    """Um cartão do e-mail: foto, nome, situação e etiquetas."""
    h = escape
    foto = (f'<img src="cid:{cid}" width="64" height="64" alt="" style="display:block;border-radius:8px">' if cid else
            '<div style="width:64px;height:64px;border-radius:8px;background:#e3ecea;font-size:28px;line-height:64px;text-align:center">💊</div>')
    linhas, etiquetas = [], []
    if m["comprar"]:
        if m.get("acabando"):
            texto = "Marcado como <b>acabando</b>."
        else:
            acaba = date.today() + timedelta(days=int(m["dias_estoque"]))
            texto = (f"{'Frasco' if m.get('prazo') else 'Estoque'} para <b>{m['dias_estoque']} dia(s)</b>, "
                     f"acaba por volta de {acaba:%d/%m}.")
        linhas.append(texto + (f" O tratamento ainda tem {m['dias_trat']} dia(s)." if m["dias_trat"] is not None else ""))
        etiquetas.append(("Comprar", "#fdeceb", "#b3261e"))
    if m["dias_trat"] is not None and m["dias_trat"] <= 2:
        linhas.append(f"O tratamento termina em <b>{m['dias_trat']} dia(s)</b>.")
        etiquetas.append((f"Termina em {m['dias_trat']}d", "#fff4e0", "#9a5d00"))
    tags = "".join(f'<div style="margin-bottom:6px"><span style="display:inline-block;padding:4px 10px;border-radius:12px;'
                   f'background:{bg};color:{cor};font-size:12px;font-weight:bold">{t}</span></div>' for t, bg, cor in etiquetas)
    return f"""
    <table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="margin-bottom:12px;background:#ffffff;border:1px solid #dce6e5;border-radius:10px">
      <tr>
        <td width="64" valign="top" style="padding:14px">{foto}</td>
        <td valign="top" style="padding:14px 8px 14px 0;{FONTE}">
          <div style="font-size:17px;font-weight:bold;color:#1f3236">{h(com_mg(m))}</div>
          <div style="font-size:14px;color:#1f3236;margin-top:8px;line-height:1.45">{"<br>".join(linhas)}</div>
        </td>
        <td valign="top" align="right" style="padding:14px">{tags}</td>
      </tr>
    </table>"""

def texto_email(meds):
    grupos = {}
    for m in meds:
        grupos.setdefault(m["pessoa"], []).append(m)
    partes = []
    for pessoa in sorted(grupos, key=str.casefold):
        itens = grupos[pessoa]
        linhas = [pessoa]
        comprar = [m for m in itens if m["comprar"]]
        terminando = [m for m in itens if m["dias_trat"] is not None and m["dias_trat"] <= 2]
        if comprar:
            linhas.append("  Para comprar:")
            linhas.extend(f"  - {com_mg(m)}: {situacao(m)}" for m in comprar)
        if terminando:
            linhas.append("  Tratamento terminando:")
            linhas.extend(f"  - {com_mg(m)}: termina em {m['dias_trat']} dia(s)" for m in terminando)
        partes.append("\n".join(linhas))
    return "\n\n".join(partes)

def montar_email(meds):
    grupos = {}
    for m in meds:
        grupos.setdefault(m["pessoa"], []).append(m)
    secoes, imagens = [], {}
    for pessoa in sorted(grupos, key=str.casefold):
        itens = sorted(grupos[pessoa], key=lambda m: (
            not m["comprar"], m["dias_estoque"] if m.get("dias_estoque") is not None else float("inf")))
        cartoes = []
        for m in itens:
            cid = None
            caminho = (m.get("foto") or "").split("?")[0].lstrip("/")
            if caminho and os.path.exists(caminho):
                dados, sub = miniatura(caminho)
                if dados:
                    cid = f"med{m['id']}"
                    imagens[cid] = (dados, sub)
            cartoes.append(cartao_email(m, cid))
        n = sum(1 for m in itens if m["comprar"])
        n_terminando = sum(1 for m in itens if m["dias_trat"] is not None and m["dias_trat"] <= 2)
        resumo = " · ".join(label for count, label in (
            (n, f"{n} para comprar"), (n_terminando, f"{n_terminando} tratamento(s) terminando")) if count)
        secoes.append(f"""
          <tr><td style="padding:18px 0 8px;{FONTE}">
            <div style="font-size:18px;font-weight:bold;color:#1f3236">{escape(pessoa)}</div>
            <div style="font-size:12px;color:#5f777b;margin-top:3px">{resumo}</div>
          </td></tr>
          <tr><td>{"".join(cartoes)}</td></tr>""")
    n = sum(1 for m in meds if m["comprar"])
    titulo = f"{n} remédio(s) para comprar" if n else "Atenção aos tratamentos"
    html = f"""<!doctype html><html><body style="margin:0;padding:0;background:#f7faf9">
    <table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="background:#f7faf9"><tr><td align="center" style="padding:24px 12px">
      <table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="max-width:560px">
        <tr><td style="background:#12807f;border-radius:12px 12px 0 0;padding:22px 24px;{FONTE}">
          <div style="font-size:13px;color:#cfeceb">{date.today():%d/%m/%Y}</div>
          <div style="font-size:22px;font-weight:bold;color:#ffffff;margin-top:2px">💊 {titulo}</div>
        </td></tr>
        {"".join(secoes)}
        <tr><td align="center" style="padding:10px;font-size:12px;color:#5f777b;{FONTE}">Enviado pelo seu Controle de remédios</td></tr>
      </table>
    </td></tr></table></body></html>"""
    return html, imagens, f"💊 {titulo}"

def situacao(m):
    if m.get("acabando"): return "marcado como 'está acabando'"
    d = int(m["dias_estoque"])
    if d < 1: return "acaba hoje"
    ate = date.today() + timedelta(days=d)
    return f"{'frasco' if m.get('prazo') else 'estoque'} para {d} dia(s) (até {ate:%d/%m})"

def texto_telegram(meds):
    """Aviso de compra para o Telegram: agrupado por pessoa, com negrito e emojis."""
    comprar = [m for m in meds if m["comprar"]]
    terminando = [m for m in meds if m["dias_trat"] is not None and m["dias_trat"] <= 2]
    partes = []
    if comprar:
        linhas = ["🛒 <b>Para comprar</b>"]
        for pessoa in sorted(dict.fromkeys(m["pessoa"] for m in comprar), key=str.casefold):
            linhas.append(f"\n👤 <b>{escape(pessoa)}</b>")
            linhas += [f"{ICONE.get(m.get('unidade'), '💊')} {escape(com_mg(m))}\n      <i>{escape(situacao(m))}</i>"
                       for m in comprar if m["pessoa"] == pessoa]
        partes.append("\n".join(linhas))
    if terminando:
        linhas = ["⏳ <b>Tratamento terminando</b>"]
        for pessoa in sorted(dict.fromkeys(m["pessoa"] for m in terminando), key=str.casefold):
            linhas.append(f"\n👤 <b>{escape(pessoa)}</b>")
            linhas += [f"• {escape(com_mg(m))} · termina em {m['dias_trat']} dia(s)"
                       for m in terminando if m["pessoa"] == pessoa]
        partes.append("\n".join(linhas))
    return "\n\n".join(partes)

def alertas():
    with db() as c:
        ms = c.execute("SELECT m.*, p.nome pessoa FROM meds m JOIN pessoas p ON p.id=m.pessoa_id WHERE ativo=1").fetchall()
    L, atencao = [], []
    for m in map(resumo, ms):
        fim_perto = m["dias_trat"] is not None and m["dias_trat"] <= 2
        if m["comprar"]:
            L.append(f"🛒 {m['pessoa']} - {com_mg(m)}: {situacao(m)}"
                     + (f", tratamento ainda tem {m['dias_trat']}." if m["dias_trat"] is not None else "."))
        if fim_perto:
            L.append(f"⏳ {m['pessoa']} - {com_mg(m)}: tratamento termina em {m['dias_trat']} dia(s).")
        if m["comprar"] or fim_perto: atencao.append(m)
    if L:
        atencao.sort(key=lambda m: not m["comprar"])  # "comprar" primeiro
        html, imagens, assunto = montar_email(atencao)
        notificar(texto_email(atencao), html, imagens, assunto, texto_telegram(atencao))
    return L

def alertas_diarios():
    """Garante o envio do alerta diário após as 09:00 mesmo se o PC estava desligado."""
    agora = datetime.now()
    hoje = date.today().isoformat()
    if agora.hour < 9 or ler_estado("ultimo_alerta_data") == hoje:
        return
    salvar_estado("ultimo_alerta_data", hoje)
    alertas()

def mudar_dose(c, i, novo):
    """Marca a dose como 'tomada' ou 'esquecida' e ajusta o estoque (esquecida devolve, tomada desconta)."""
    d = c.execute("SELECT * FROM doses WHERE id=?", (i,)).fetchone()
    if d["status"] == novo: return
    c.execute("UPDATE doses SET status=? WHERE id=?", (novo, i))
    c.execute("UPDATE meds SET estoque=MAX(estoque+?,0) WHERE id=? AND unidade!='gota'",
              (d["qtd"] if novo == "esquecida" else -d["qtd"], d["med_id"]))

# ---------- lembretes no Telegram, com botões "Tomei" e "Não tomei" ----------
UNID = {"comprimido": "cp", "gota": "gotas", "ml": "mL", "jato": "jatos", "unidade": "un"}

def qtd_txt(m):
    """1 -> '1 cp', 0.5 -> '½ cp', 2 gotas -> '2 gotas'."""
    n, un = m["dose"], m.get("unidade") or "comprimido"
    if un == "comprimido" and n * 4 == int(n * 4):
        q = int(n * 4)
        return f"{q // 4 or ''}{['', '¼', '½', '¾'][q % 4]} cp"
    return f"{str(n).rstrip('0').rstrip('.').replace('.', ',')} {UNID.get(un, 'cp')}"

ICONE = {"comprimido": "💊", "gota": "💧", "ml": "🧴", "jato": "💨", "unidade": "🩹"}

def texto_lembrete(nome, quando, itens, rodape=""):
    """Mensagem do lembrete em HTML do Telegram. itens = lista de (remédio, quantidade)."""
    hora = quando[11:]
    periodo = "🌅 Manhã" if hora < "12:00" else "☀️ Tarde" if hora < "18:00" else "🌙 Noite"
    linhas = [f"{periodo} · <b>{hora}</b>", f"<i>{escape(nome)}</i>", ""]
    for m, qtd in itens:
        linhas.append(f"{ICONE.get(m.get('unidade'), '💊')} <b>{escape(com_mg(m))}</b> · {qtd_txt({**m, 'dose': qtd})}")
    return "\n".join(linhas) + (f"\n\n{rodape}" if rodape else "")

class TelegramErro(RuntimeError):
    def __init__(self, msg, code=0, retry_after=None):
        super().__init__(msg)
        self.code = code
        self.retry_after = retry_after

def ler_estado(chave, padrao=None):
    with db() as c:
        r = c.execute("SELECT valor FROM estado WHERE chave=?", (chave,)).fetchone()
        return r["valor"] if r else padrao

def salvar_estado(chave, valor):
    with db() as c:
        c.execute("INSERT INTO estado(chave, valor) VALUES(?,?) ON CONFLICT(chave) DO UPDATE SET valor=excluded.valor",
                  (chave, str(valor)))

def dividir_texto_telegram(texto, limite=4000):
    """Divide mensagens longas em blocos de até 4000 chars preservando quebras de linha."""
    if len(texto) <= limite:
        return [texto]
    partes, atual, tam = [], [], 0
    for linha in texto.split("\n"):
        extra = len(linha) + (1 if atual else 0)
        if atual and tam + extra > limite:
            partes.append("\n".join(atual))
            atual, tam = [linha], len(linha)
        elif len(linha) > limite:
            if atual:
                partes.append("\n".join(atual))
                atual, tam = [], 0
            for i in range(0, len(linha), limite):
                partes.append(linha[i:i + limite])
        else:
            atual.append(linha)
            tam += extra
    if atual:
        partes.append("\n".join(atual))
    return partes

def tg(metodo, _http_timeout=20, _corpo=None, _tipo=None, **p):
    """Chama a API do Telegram. Em caso de erro, mostra o motivo que o Telegram deu.
    _corpo/_tipo: corpo já pronto (usado para enviar arquivos em multipart)."""
    dados = {k: json.dumps(v) if isinstance(v, (dict, list)) else v for k, v in p.items()}
    try:
        req = urllib.request.Request(
            f"https://api.telegram.org/bot{E('TELEGRAM_TOKEN')}/{metodo}",
            data=_corpo if _corpo is not None else urllib.parse.urlencode(dados).encode(),
            headers={"Content-Type": _tipo} if _tipo else {})
        r = urllib.request.urlopen(req, timeout=_http_timeout)
    except urllib.error.HTTPError as e:
        motivo, retry_after = "", None
        try:
            corpo = json.load(e)
            motivo = corpo.get("description", "")
            retry_after = (corpo.get("parameters") or {}).get("retry_after")
        except Exception:
            pass
        raise TelegramErro(f"{metodo} -> {e.code} {motivo}", code=e.code, retry_after=retry_after) from None
    return json.load(r)

def tg_arquivos(metodo, campos, arquivos):
    """Chama a API do Telegram enviando imagens (multipart). arquivos = {nome_do_campo: bytes JPEG}."""
    limite = os.urandom(8).hex()
    corpo = io.BytesIO()
    for k, v in campos.items():
        v = json.dumps(v) if isinstance(v, (dict, list)) else str(v)
        corpo.write(f'--{limite}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'.encode())
    for k, dados in arquivos.items():
        corpo.write(f'--{limite}\r\nContent-Disposition: form-data; name="{k}"; filename="{k}.jpg"\r\n'
                    f'Content-Type: image/jpeg\r\n\r\n'.encode())
        corpo.write(dados); corpo.write(b"\r\n")
    corpo.write(f"--{limite}--\r\n".encode())
    return tg(metodo, _http_timeout=60, _corpo=corpo.getvalue(), _tipo=f"multipart/form-data; boundary={limite}")

def _abrir_rgb(caminho):
    """Abre a foto como RGB (fundo branco se tiver transparência)."""
    from PIL import Image
    im = Image.open(caminho)
    if im.mode in ("RGBA", "LA", "P"):
        im = im.convert("RGBA"); fundo = Image.new("RGB", im.size, "white"); fundo.paste(im, mask=im.split()[-1]); return fundo
    return im.convert("RGB")

def foto_telegram(caminho):
    """Foto do remédio como JPEG de até 900 px."""
    try:
        im = _abrir_rgb(caminho)
        im.thumbnail((900, 900)); buf = io.BytesIO(); im.save(buf, "JPEG", quality=85)
        return buf.getvalue()
    except Exception:
        dados = open(caminho, "rb").read()
        return dados if len(dados) < 5_000_000 else None

def colagem_fotos(meds, celula=420):
    """Junta as fotos dos remédios numa imagem só (grade, até 12). 1 foto = ela mesma. Sem fotos ou sem Pillow = None."""
    try:
        from PIL import Image, ImageOps
    except Exception:
        return None
    imgs, vistos = [], set()
    for m in meds:
        if m["id"] in vistos: continue
        vistos.add(m["id"])
        caminho = (m.get("foto") or "").split("?")[0].lstrip("/")
        if not (caminho and os.path.exists(caminho)): continue
        try: imgs.append((caminho, _abrir_rgb(caminho)))
        except Exception: continue
    imgs = imgs[:12]
    if not imgs: return None
    if len(imgs) == 1: return foto_telegram(imgs[0][0])
    n = len(imgs); colunas = 2 if n <= 4 else 3 if n <= 9 else 4; linhas = -(-n // colunas)
    tela = Image.new("RGB", (colunas * celula, linhas * celula), (232, 232, 232))
    for i, (_, im) in enumerate(imgs):
        x0, y0 = (i % colunas) * celula, (i // colunas) * celula
        tela.paste(Image.new("RGB", (celula - 8, celula - 8), "white"), (x0 + 4, y0 + 4))
        cx = ImageOps.contain(im, (celula - 24, celula - 24))
        tela.paste(cx, (x0 + (celula - cx.width) // 2, y0 + (celula - cx.height) // 2))
    buf = io.BytesIO(); tela.save(buf, "JPEG", quality=85)
    return buf.getvalue()

def tg_enviar_foto(chat_id, texto, foto, **extra):
    """Lembrete com foto: a foto vai com o texto na legenda e com os botões. Se a foto falhar, manda só o texto."""
    campos = {"chat_id": chat_id, "caption": texto, **extra}
    for tentativa in range(3):
        try:
            return tg_arquivos("sendPhoto", campos, {"photo": foto})
        except TelegramErro as e:
            if e.code == 429 and tentativa < 2: time.sleep(min(float(e.retry_after or 3), 15))
            elif (e.code or 0) >= 500 and tentativa < 2: time.sleep(1.5 * (tentativa + 1))
            else: break
        except Exception:
            if tentativa < 2: time.sleep(1.5 * (tentativa + 1))
            else: break
    print(f"Telegram: não consegui enviar a foto ({chat_id}); mandando só o texto.")
    return tg_enviar(chat_id, texto, **extra)

def enviar_lista_com_fotos(chat_id, texto, meds):
    """Manda o texto (HTML) com as fotos dos remédios: sem foto = mensagem normal; 1 foto = foto com legenda;
    2 ou mais = álbum (até 10 por vez) com o texto na legenda. Se o texto não couber na legenda, vai em seguida."""
    fotos, vistos = [], set()
    for m in meds:
        if m["id"] in vistos: continue
        vistos.add(m["id"])
        caminho = (m.get("foto") or "").split("?")[0].lstrip("/")
        dados = foto_telegram(caminho) if caminho and os.path.exists(caminho) else None
        if dados: fotos.append(dados)
    cabe = len(texto) <= 1000  # limite da legenda no Telegram: 1024
    if not fotos:
        tg("sendMessage", chat_id=chat_id, text=texto, parse_mode="HTML"); return
    for i in range(0, len(fotos), 10):
        lote = fotos[i:i + 10]
        legenda = {"caption": texto, "parse_mode": "HTML"} if i == 0 and cabe else {}
        if len(lote) == 1:
            tg_arquivos("sendPhoto", {"chat_id": chat_id, **legenda}, {"photo": lote[0]})
        else:
            media = [{"type": "photo", "media": f"attach://f{j}", **(legenda if j == 0 else {})} for j in range(len(lote))]
            tg_arquivos("sendMediaGroup", {"chat_id": chat_id, "media": media}, {f"f{j}": d for j, d in enumerate(lote)})
    if not cabe: tg("sendMessage", chat_id=chat_id, text=texto, parse_mode="HTML")

def tg_enviar(chat_id, texto, **extra):
    """Envia mensagem longa em partes, com retentativas para falhas temporárias."""
    partes = dividir_texto_telegram(texto)
    ultimo = None
    for idx, parte in enumerate(partes):
        params = dict(extra) if idx == len(partes) - 1 else {k: v for k, v in extra.items() if k != "reply_markup"}
        for tentativa in range(3):
            try:
                ultimo = tg("sendMessage", chat_id=chat_id, text=parte, **params)
                break
            except TelegramErro as e:
                if e.code == 429 and tentativa < 2:
                    time.sleep(min(float(e.retry_after or 3), 15))
                elif e.code >= 500 and tentativa < 2:
                    time.sleep(1.5 * (tentativa + 1))
                else:
                    raise
            except Exception:
                if tentativa < 2:
                    time.sleep(1.5 * (tentativa + 1))
                else:
                    raise
    return ultimo

def enviar_telegram_paralelo(destinos, texto, foto=None, **extra):
    """Envia a mesma mensagem simultaneamente para todos os chat_ids configurados."""
    if not destinos:
        return {}
    resultados = {}
    with ThreadPoolExecutor(max_workers=len(destinos)) as pool:
        envio = (lambda d: tg_enviar_foto(d, texto, foto, **extra)) if foto else (lambda d: tg_enviar(d, texto, **extra))
        futuros = {d: pool.submit(envio, d) for d in destinos}
        for d, fut in futuros.items():
            try:
                resultados[d] = fut.result()
            except Exception as e:
                resultados[d] = e
    return resultados

def lembretes():
    """A cada minuto: garante o envio de todo lembrete devido (sem limite de atraso). Aviso N min ANTES da dose
    (LEMBRETE_ANTES_MIN, padrão 5) e reforço N min DEPOIS do horário da dose (LEMBRETE_REFORCO_MIN, padrão 5)."""
    destinos = telegram_chat_ids()
    if not (E("TELEGRAM_TOKEN") and destinos) or E("TELEGRAM_LEMBRETES", "sim").lower() == "nao": return
    agora, grupos = datetime.now(), {}
    try: antes = timedelta(minutes=max(0, min(int(E("LEMBRETE_ANTES_MIN", "5") or 0), 120)))  # minutos antes da dose
    except ValueError: antes = timedelta(minutes=5)
    try: reforco_min = max(0, min(int(E("LEMBRETE_REFORCO_MIN", "5") or 0), 120))  # minutos depois do horário da dose
    except ValueError: reforco_min = 5
    reforco = timedelta(minutes=reforco_min)
    with db() as c:
        for m in c.execute("SELECT m.*, p.nome pessoa FROM meds m JOIN pessoas p ON p.id=m.pessoa_id WHERE m.ativo=1 AND m.horarios!=''"):
            fim = fim_trat(m)
            desde = max(datetime.fromisoformat(m["posologia_desde"] or m["criado_em"]), datetime.fromisoformat(m["inicio"]))
            for dia in (agora.date(), agora.date() + timedelta(days=1)):  # amanhã, para doses logo após a meia-noite
                for h in horas(m):
                    q = datetime.combine(dia, datetime.strptime(h, "%H:%M").time())
                    aviso = q - antes
                    if aviso <= agora and q >= desde and not (fim and q >= fim):
                        grupos.setdefault((m["pessoa_id"], m["pessoa"], q.isoformat(timespec="minutes")), []).append(dict(m))
        for (pid, nome, quando), lista in grupos.items():
            c.execute("INSERT OR IGNORE INTO avisos VALUES(?,?)", (pid, quando))
    for (pid, nome, quando), lista in grupos.items():
        itens = [(m, m["dose"]) for m in sorted(lista, key=lambda m: m["nome"])]
        texto = texto_lembrete(nome, quando, itens)
        botoes = [[{"text": "✅ Tomei", "callback_data": f"ok|{pid}|{quando}"},
                   {"text": "❌ Não tomei", "callback_data": f"nao|{pid}|{quando}"}]]
        with db() as c:
            pendentes1 = [d for d in destinos if not c.execute(
                "SELECT 1 FROM avisos_telegram WHERE pessoa_id=? AND quando=? AND chat_id=?",
                (pid, quando, d)).fetchone()]
            est = c.execute(
                "SELECT primeiro_em, respondido FROM telegram_lembrete_estado WHERE pessoa_id=? AND quando=?",
                (pid, quando)).fetchone()
            pendentes2 = []
            if est and est["primeiro_em"] and not est["respondido"]:
                # reforço = N min DEPOIS DA DOSE (ex.: dose 14:00 -> 14:05), e nunca colado no primeiro aviso (mín. 1 min)
                if agora >= max(datetime.fromisoformat(quando) + reforco,
                                datetime.fromisoformat(est["primeiro_em"]) + timedelta(minutes=1)):
                    pendentes2 = [d for d in destinos if not c.execute(
                        "SELECT 1 FROM avisos_telegram WHERE pessoa_id=? AND quando=? AND chat_id=?",
                        (pid, f"{quando}#2", d)).fetchone()]
        if pendentes1:
            enfileirar_lembrete(pid, quando, 1, pendentes1, texto, botoes, [m for m, _ in itens])
        if pendentes2:
            texto2 = texto_lembrete(nome, quando, itens, f"⏰ <i>Reforço ({reforco_min} min depois da dose)</i>")
            enfileirar_lembrete(pid, quando, 2, pendentes2, texto2, botoes, [m for m, _ in itens])

fila_lembretes = Queue()
lembretes_pendentes = set()
lock_lembretes_pendentes = threading.Lock()
trabalhador_lembretes = None

def enfileirar_lembrete(pid, quando, etapa, destinos, texto, botoes, meds=None):
    faltam = []
    with lock_lembretes_pendentes:
        for d in destinos:
            chave = (pid, quando, etapa, d)
            if chave not in lembretes_pendentes:
                lembretes_pendentes.add(chave)
                faltam.append(d)
    if faltam:
        fila_lembretes.put((pid, quando, etapa, faltam, texto, botoes, meds or []))

def enviar_lembretes_em_fila():
    while True:
        pid, quando, etapa, destinos, texto, botoes, meds = fila_lembretes.get()
        chave_aviso = quando if etapa == 1 else f"{quando}#2"
        try:
            foto = None  # foto só se couber na legenda (limite 1024) e se não estiver desligada (LEMBRETE_FOTOS=nao)
            if meds and len(texto) <= 1000 and E("LEMBRETE_FOTOS", "sim").lower() != "nao":
                try: foto = colagem_fotos(meds)
                except Exception as e: print("Erro ao montar a foto do lembrete:", e)
            resultados = enviar_telegram_paralelo(
                destinos, texto, foto=foto, parse_mode="HTML", reply_markup={"inline_keyboard": botoes})
            enviou_algum = False
            with db() as c:
                for destino, res in resultados.items():
                    if isinstance(res, Exception):
                        print(f"Erro Telegram (lembrete, {destino}):", res)
                    else:
                        enviou_algum = True
                        c.execute("INSERT OR IGNORE INTO avisos_telegram VALUES(?,?,?)", (pid, chave_aviso, destino))
                        msg_id = (res or {}).get("result", {}).get("message_id")
                        if msg_id:
                            c.execute(
                                "INSERT OR IGNORE INTO telegram_lembrete_msgs(pessoa_id,quando,chat_id,message_id) VALUES(?,?,?,?)",
                                (pid, quando, destino, msg_id))
                if etapa == 1 and enviou_algum:
                    c.execute(
                        """INSERT INTO telegram_lembrete_estado(pessoa_id,quando,primeiro_em,respondido) VALUES(?,?,?,0)
                           ON CONFLICT(pessoa_id,quando) DO UPDATE SET primeiro_em=COALESCE(telegram_lembrete_estado.primeiro_em, excluded.primeiro_em)""",
                        (pid, quando, datetime.now().isoformat()))
        finally:
            with lock_lembretes_pendentes:
                for destino in destinos:
                    lembretes_pendentes.discard((pid, quando, etapa, destino))
            fila_lembretes.task_done()

def tratar_clique(cq):
    """Botão apertado no Telegram: 'nao' devolve a dose ao estoque, 'ok'/'sim' confirma tomada."""
    msg = cq.get("message") or {}
    chat_id = str((msg.get("chat") or {}).get("id", ""))
    if chat_id not in telegram_chat_ids(): return
    if (cq.get("data") or "").startswith("e:"): return tratar_menu_estoque(cq, chat_id, cq["data"])
    partes = (cq.get("data") or "").split("|", 2)
    if len(partes) != 3: return
    acao, pid, quando = partes
    def tentar(metodo, **p):  # um erro aqui não pode derrubar o resto
        try: tg(metodo, **p)
        except Exception as e:
            if "too old" not in str(e) and "not modified" not in str(e): print("Erro Telegram (clique):", e)
    with db() as c:
        meds = [dict(m) for m in c.execute(
            "SELECT m.*, p.nome pessoa FROM meds m JOIN pessoas p ON p.id=m.pessoa_id WHERE m.pessoa_id=? AND m.ativo=1 ORDER BY m.nome", (pid,))
            if quando[11:] in horas(m)]
        if not meds:
            if cq.get("id"): tentar("answerCallbackQuery", callback_query_id=cq["id"], text="Posologia alterada ou medicamento desativado.")
            return False
        for m in meds:
            d = c.execute("SELECT * FROM doses WHERE med_id=? AND quando=?", (m["id"], quando)).fetchone()
            if acao == "nao":
                if d: mudar_dose(c, d["id"], "esquecida")
                else: c.execute("INSERT INTO doses(med_id,quando,qtd,status) VALUES(?,?,?,'esquecida')", (m["id"], quando, m["dose"]))  # lembrete veio antes da hora
            elif acao in ("sim", "ok"):
                if d: mudar_dose(c, d["id"], "tomada")
                else:
                    c.execute("INSERT INTO doses(med_id,quando,qtd,status) VALUES(?,?,?,'tomada')", (m["id"], quando, m["dose"]))
                    if m["unidade"] != "gota":
                        c.execute("UPDATE meds SET estoque=MAX(estoque-?,0) WHERE id=?", (m["dose"], m["id"]))
        itens = [(m, m["dose"]) for m in meds]
        c.execute(
            "INSERT INTO telegram_lembrete_estado(pessoa_id,quando,respondido) VALUES(?,?,1) ON CONFLICT(pessoa_id,quando) DO UPDATE SET respondido=1",
            (pid, quando))
        alvos = {(r["chat_id"], r["message_id"]) for r in c.execute(
            "SELECT chat_id, message_id FROM telegram_lembrete_msgs WHERE pessoa_id=? AND quando=?", (pid, quando)).fetchall()}
        alvos |= {(r["chat_id"], r["message_id"]) for r in c.execute(
            "SELECT chat_id, message_id FROM avisos_telegram_msgs WHERE pessoa_id=? AND quando=?", (pid, quando)).fetchall()}
    if msg.get("message_id"):
        alvos.add((chat_id, msg["message_id"]))
    if cq.get("id"): tentar("answerCallbackQuery", callback_query_id=cq["id"])
    if acao == "nao":
        rodape, botoes = "❌ <b>Não tomei</b> · registrado", [[{"text": "↩️ Tomei agora", "callback_data": f"sim|{pid}|{quando}"}]]
    else:
        rodape, botoes = f"✅ <b>Tomei</b> · {datetime.now():%H:%M}", []
    extra = {"reply_markup": {"inline_keyboard": botoes}} if botoes else {}  # sem botões = não enviar o campo
    novo_texto = texto_lembrete(itens[0][0]["pessoa"], quando, itens, rodape)
    def editar(alvo_chat, alvo_msg):  # mensagem de texto -> edita o texto; mensagem com foto -> edita a legenda
        try:
            try:
                tg("editMessageText", chat_id=alvo_chat, message_id=alvo_msg, parse_mode="HTML", text=novo_texto, **extra)
            except TelegramErro as e:
                if "no text in the message" not in str(e): raise
                tg("editMessageCaption", chat_id=alvo_chat, message_id=alvo_msg, parse_mode="HTML", caption=novo_texto, **extra)
        except Exception as e:
            if "too old" not in str(e) and "not modified" not in str(e): print("Erro Telegram (clique):", e)
    with ThreadPoolExecutor(max_workers=max(1, len(alvos))) as pool:
        for alvo_chat, alvo_msg in alvos:
            pool.submit(editar, alvo_chat, alvo_msg)
    return True

# ---------- comandos de texto: /tomei e /naotomei ----------

COMANDOS = {"tomei": "ok", "naotomei": "nao"}
COMANDOS_MENU = [
    {"command": "doses", "description": "Doses de hoje, com fotos"},
    {"command": "compras", "description": "O que precisa comprar, com fotos"},
    {"command": "estoque", "description": "Menu do estoque: ver, ajustar e + caixa (ou /estoque vania)"},
    {"command": "tomei", "description": "Marcar todas as doses pendentes como tomadas"},
    {"command": "naotomei", "description": "Marcar todas as doses pendentes como não tomadas"},
]
AJUDA_COMANDOS = "Não conheço esse comando. Use /doses, /compras, /estoque, /tomei ou /naotomei."

def comando_compras(chat_id):
    """/compras: o que precisa comprar, uma mensagem por pessoa, com as fotos dos remédios."""
    with db() as c:
        ms = [resumo(m) for m in c.execute(
            "SELECT m.*, p.nome pessoa FROM meds m JOIN pessoas p ON p.id=m.pessoa_id WHERE m.ativo=1")]
    comprar = [m for m in ms if m["comprar"]]
    if not comprar:
        tg("sendMessage", chat_id=chat_id, text="Nada para comprar agora 👍"); return
    for pessoa in sorted(dict.fromkeys(m["pessoa"] for m in comprar), key=str.casefold):
        itens = sorted((m for m in comprar if m["pessoa"] == pessoa),
                       key=lambda m: m["dias_estoque"] if m.get("dias_estoque") is not None else float("inf"))
        linhas = ["🛒 <b>Para comprar</b>", f"<i>{escape(pessoa)}</i>", ""]
        linhas += [f"{ICONE.get(m.get('unidade'), '💊')} <b>{escape(com_mg(m))}</b>\n      <i>{escape(situacao(m))}</i>" for m in itens]
        enviar_lista_com_fotos(chat_id, "\n".join(linhas), itens)

def linha_estoque(m):
    """Uma linha do /estoque. Não quebra para remédio sem posologia ou colírio sem dados do frasco."""
    un = m.get("unidade") or "comprimido"
    if m.get("acabando"): sit = "marcado como 'está acabando'"
    elif m.get("dias_estoque") is None: sit = "sem previsão (defina a posologia)" if un != "gota" else "sem previsão do frasco"
    else: sit = situacao(m)
    fim = fim_trat(m)
    if fim: sit += f" · tratamento até {fim - timedelta(days=1):%d/%m}"
    qtd = "" if un == "gota" else f" · {qtd_txt({**m, 'dose': m['estoque']})}"  # colírio: o que vale é a duração do frasco
    return f"{'🛒' if m['comprar'] else ICONE.get(un, '💊')} <b>{escape(com_mg(m))}</b>{qtd}\n      <i>{escape(sit)}</i>"

def enviar_estoque(chat_id, alvos, geral):
    """Manda o estoque (uma mensagem por pessoa, com fotos). alvos = [(id, nome)]."""
    with db() as c:
        ms = [resumo(m) for m in c.execute(
            "SELECT m.*, p.nome pessoa FROM meds m JOIN pessoas p ON p.id=m.pessoa_id WHERE m.ativo=1")]
    enviou = False
    for pid, nome in alvos:
        itens = sorted((m for m in ms if m["pessoa_id"] == pid),
                       key=lambda m: (not m["comprar"], m["dias_estoque"] if m.get("dias_estoque") is not None else float("inf"), m["nome"]))
        if not itens:
            if not geral: tg("sendMessage", chat_id=chat_id, text=f"{nome}: nenhum remédio ativo."); enviou = True
            continue
        linhas = ["📦 <b>Estoque</b>", f"<i>{escape(nome)}</i>", ""] + [linha_estoque(m) for m in itens]
        enviar_lista_com_fotos(chat_id, "\n".join(linhas), itens); enviou = True
    if geral and not enviou: tg("sendMessage", chat_id=chat_id, text="Nenhum remédio ativo cadastrado.")

def comando_estoque(chat_id, pedido=""):
    """/estoque: abre o menu. /estoque geral | /estoque nome, nome...: mostra direto (nome sem acento, minúsculo ou pedaço)."""
    with db() as c: pessoas = [(r["id"], r["nome"]) for r in c.execute("SELECT id, nome FROM pessoas")]
    pessoas.sort(key=lambda p: p[1].casefold())
    pedidos = [t.strip() for t in re.split(r"[,;]|\s+e\s+", pedido) if t.strip()]
    if not pedidos:
        texto, botoes = tela_estoque_principal()
        tg("sendMessage", chat_id=chat_id, text=texto, parse_mode="HTML", reply_markup={"inline_keyboard": botoes}); return
    if any(norm(t) in ("geral", "todos", "todas", "tudo") for t in pedidos):
        enviar_estoque(chat_id, pessoas, True); return
    alvos, faltou = [], []
    for t in pedidos:
        achadas = [p for p in pessoas if norm(t) in norm(p[1])]
        if not achadas and " " in t:  # "/estoque vania maria" (sem vírgula): tenta palavra por palavra
            for palavra in t.split():
                achada = [p for p in pessoas if norm(palavra) in norm(p[1])]
                if achada: alvos += [p for p in achada if p not in alvos]
                else: faltou.append(palavra)
        elif achadas: alvos += [p for p in achadas if p not in alvos]
        else: faltou.append(t)
    if faltou:
        nomes = ", ".join(p[1] for p in pessoas) or "nenhuma"
        tg("sendMessage", chat_id=chat_id, text=f"Não encontrei: {', '.join(faltou)}.\nPessoas cadastradas: {nomes}.")
    enviar_estoque(chat_id, alvos, False)

# ---------- menu do /estoque (botões que trocam de tela na mesma mensagem) ----------
# callback_data: e:m (menu) · e:t (ver todos) · e:p:<pessoa> · e:v:<pessoa> (ver) · e:a:<pessoa> (escolher remédio)
#   e:r:<med> (cartão) · e:d:<med>:<±n> (somar/subtrair; também serve de "desfazer") · e:c:<med> (+caixa) · e:cq:<med> (+caixa, digitar)
#   e:s:<med> (definir quantidade) · e:f:<med> / e:fq:<med> (novo frasco) · e:k:<med> (acabando) · e:x:<med> (cancelar)

ESPERANDO = {}  # chat_id -> {"acao", "med", "msg", "ate"}: o bot pediu um número e espera a resposta
UNID = {  # (abreviação, plural, embalagem)
    "comprimido": ("cp", "comprimidos", "caixa"), "gota": ("gotas", "gotas", "frasco"), "ml": ("mL", "mL", "frasco"),
    "jato": ("jatos", "jatos", "frasco"), "unidade": ("un", "unidades", "caixa")}
def unid(m): return UNID.get(m.get("unidade") or "comprimido", UNID["comprimido"])
def _bt(texto, dados): return {"text": texto, "callback_data": dados}
def _num(x): return f"{x:g}"

def _med_completo(c, mid):
    r = c.execute("SELECT m.*, p.nome pessoa FROM meds m JOIN pessoas p ON p.id=m.pessoa_id WHERE m.id=?", (mid,)).fetchone()
    return resumo(r) if r else None

def tela_estoque_principal():
    with db() as c:
        pessoas = [(r["id"], r["nome"]) for r in c.execute(
            "SELECT p.id, p.nome FROM pessoas p WHERE EXISTS(SELECT 1 FROM meds m WHERE m.pessoa_id=p.id AND m.ativo=1)")]
    if not pessoas: return "Nenhum remédio ativo cadastrado.", []
    pessoas.sort(key=lambda p: p[1].casefold())
    botoes = [[_bt("📋 Ver estoque de todos", "e:t")]]
    nomes = [_bt(f"👤 {nome}", f"e:p:{pid}") for pid, nome in pessoas]
    botoes += [nomes[i:i + 2] for i in range(0, len(nomes), 2)]
    return "📦 <b>Estoque</b>\nEscolha uma pessoa ou veja o de todos:", botoes

def tela_estoque_pessoa(pid):
    with db() as c:
        p = c.execute("SELECT nome FROM pessoas WHERE id=?", (pid,)).fetchone()
        ms = [resumo(m) for m in c.execute("SELECT m.*, p.nome pessoa FROM meds m JOIN pessoas p ON p.id=m.pessoa_id WHERE m.pessoa_id=? AND m.ativo=1", (pid,))]
    if not p: return None
    comprar = sum(1 for m in ms if m["comprar"])
    resumo_txt = f"{len(ms)} remédio(s) ativo(s)" + (f" · 🛒 {comprar} para comprar" if comprar else "")
    return (f"📦 <b>Estoque</b>\n<i>{escape(p['nome'])}</i>\n{resumo_txt}",
            [[_bt("📋 Ver estoque (com fotos)", f"e:v:{pid}")], [_bt("🛠 Ajustar / + Caixa", f"e:a:{pid}")], [_bt("⬅ Voltar", "e:m")]])

def tela_estoque_lista(pid):
    with db() as c:
        p = c.execute("SELECT nome FROM pessoas WHERE id=?", (pid,)).fetchone()
        ms = [resumo(m) for m in c.execute("SELECT m.*, p.nome pessoa FROM meds m JOIN pessoas p ON p.id=m.pessoa_id WHERE m.pessoa_id=? AND m.ativo=1", (pid,))]
    if not p: return None
    ms.sort(key=lambda m: (not m["comprar"], m["nome"].casefold()))
    botoes = []
    for m in ms:
        rotulo = f"{'🛒 ' if m['comprar'] else ''}{com_mg(m)}" + ("" if (m.get("unidade") == "gota") else f" · {qtd_txt({**m, 'dose': m['estoque']})}")
        botoes.append([_bt(rotulo[:60], f"e:r:{m['id']}")])
    botoes.append([_bt("⬅ Voltar", f"e:p:{pid}")])
    return f"🛠 <b>Qual remédio?</b>\n<i>{escape(p['nome'])}</i>", botoes

def tela_estoque_med(mid, aviso="", desfazer=None):
    with db() as c: m = _med_completo(c, mid)
    if not m: return None
    ab, plural, emb = unid(m); pid = m["pessoa_id"]
    texto = f"<i>{escape(m['pessoa'])}</i>\n\n{linha_estoque(m)}" + (f"\n\n{aviso}" if aviso else "")
    b = []
    if desfazer: b.append([_bt("↩️ Desfazer", f"e:d:{mid}:{_num(desfazer)}")])
    if (m.get("unidade") or "comprimido") == "gota":  # colírio: controla pela duração do frasco
        dias = m.get("dias_frasco")
        b.append([_bt(f"🧴 Novo frasco ({dias} dias)", f"e:f:{mid}"), _bt("Outro prazo…", f"e:fq:{mid}")] if dias else [_bt("🧴 Novo frasco…", f"e:fq:{mid}")])
        b.append([_bt("✅ Desmarcar 'acabando'" if m.get("acabando") else "⚠️ Marcar 'acabando'", f"e:k:{mid}")])
    else:
        b.append([_bt("➖ 1", f"e:d:{mid}:-1"), _bt("➕ 1", f"e:d:{mid}:1")])
        cx = m.get("comp_por_caixa")
        b.append([_bt(f"📦 + {emb.capitalize()} ({cx} {ab})", f"e:c:{mid}"), _bt("Outro tamanho…", f"e:cq:{mid}")] if cx
                 else [_bt(f"📦 + {emb.capitalize()}…", f"e:cq:{mid}")])
        b.append([_bt("✏️ Definir quantidade", f"e:s:{mid}")])
    b.append([_bt("⬅ Voltar", f"e:a:{pid}")])
    return texto, b

def estoque_somar(mid, delta, caixa=False):
    """Soma (ou subtrai) do estoque, como o site. Devolve (aviso, delta p/ desfazer) ou (erro, None)."""
    with db() as c:
        m = c.execute("SELECT * FROM meds WHERE id=?", (mid,)).fetchone()
        if not m: return "Remédio não encontrado.", None
        antes = m["estoque"] or 0
        if antes + delta < 0: return f"Não dá para tirar isso: você só tem {qtd_txt({**dict(m), 'dose': antes})}.", None
        if caixa: c.execute("UPDATE meds SET estoque=estoque+?, comp_por_caixa=? WHERE id=?", (delta, int(delta), mid))
        else: c.execute("UPDATE meds SET estoque=estoque+? WHERE id=?", (delta, mid))
    q = lambda v: qtd_txt({**dict(m), "dose": v})
    return f"✅ {'+ ' + unid(dict(m))[2].capitalize() if caixa else 'Ajuste'}: {q(antes)} → {q(antes + delta)}", -delta

def estoque_definir(mid, valor):
    with db() as c:
        m = c.execute("SELECT * FROM meds WHERE id=?", (mid,)).fetchone()
        if not m: return "Remédio não encontrado.", None
        antes = m["estoque"] or 0
        c.execute("UPDATE meds SET estoque=? WHERE id=?", (valor, mid))
    q = lambda v: qtd_txt({**dict(m), "dose": v})
    return f"✅ Estoque ajustado: {q(antes)} → {q(valor)}", antes - valor

def estoque_frasco(mid, dias):
    with db() as c: c.execute("UPDATE meds SET frasco_desde=?, dias_frasco=?, acabando=0 WHERE id=?", (date.today().isoformat(), dias, mid))
    return f"✅ Novo frasco começado hoje: dura {dias} dias.", None

def tratar_menu_estoque(cq, chat_id, dados):
    """Clique nos botões do menu do /estoque (chat já autorizado)."""
    msg_id = (cq.get("message") or {}).get("message_id")
    p = dados.split(":")
    def responder(texto=None):
        if cq.get("id"):
            try: tg("answerCallbackQuery", callback_query_id=cq["id"], **({"text": texto} if texto else {}))
            except Exception as e: print("Erro Telegram (answerCallbackQuery):", e)
    def mostrar(tela):
        if not tela: return
        try: tg("editMessageText", chat_id=chat_id, message_id=msg_id, parse_mode="HTML", text=tela[0], reply_markup={"inline_keyboard": tela[1]})
        except Exception as e:
            if "not modified" not in str(e): print("Erro Telegram (menu):", e)
    def num(i, tipo=float):
        try: return tipo(p[i])
        except (IndexError, ValueError): return None
    acao = p[1] if len(p) > 1 else ""
    ESPERANDO.pop(chat_id, None)  # mexer no menu cancela qualquer pergunta pendente
    if acao == "m": responder(); mostrar(tela_estoque_principal())
    elif acao == "t":
        responder("Enviando…")
        with db() as c: pessoas = sorted(((r["id"], r["nome"]) for r in c.execute("SELECT id, nome FROM pessoas")), key=lambda x: x[1].casefold())
        enviar_estoque(chat_id, pessoas, True)
    elif acao in ("p", "v", "a") and num(2, int) is not None:
        pid = num(2, int)
        if acao == "v":
            responder("Enviando…")
            with db() as c: r = c.execute("SELECT id, nome FROM pessoas WHERE id=?", (pid,)).fetchone()
            if r: enviar_estoque(chat_id, [(r["id"], r["nome"])], False)
        else:
            responder(); mostrar(tela_estoque_pessoa(pid) if acao == "p" else tela_estoque_lista(pid))
    elif acao in ("r", "d", "c", "cq", "s", "f", "fq", "k", "x") and num(2, int) is not None:
        mid = num(2, int); aviso, desfazer, toast = "", None, None
        if acao == "d":
            delta = num(3)
            if delta is None: responder(); return
            aviso, _ = estoque_somar(mid, delta)  # ➕/➖ e o próprio "Desfazer" passam por aqui e não oferecem desfazer de novo
            toast = aviso
        elif acao == "c":
            with db() as c: r = c.execute("SELECT comp_por_caixa FROM meds WHERE id=?", (mid,)).fetchone()
            if r and r["comp_por_caixa"]: aviso, desfazer = estoque_somar(mid, float(r["comp_por_caixa"]), caixa=True)
            else: acao = "cq"
        elif acao == "f":
            with db() as c: r = c.execute("SELECT dias_frasco FROM meds WHERE id=?", (mid,)).fetchone()
            if r and r["dias_frasco"]: aviso, desfazer = estoque_frasco(mid, int(r["dias_frasco"]))
            else: acao = "fq"
        elif acao == "k":
            with db() as c: c.execute("UPDATE meds SET acabando=1-COALESCE(acabando,0) WHERE id=?", (mid,))
        if acao in ("cq", "s", "fq"):  # precisa de um número: pergunta e espera a resposta
            with db() as c: m = _med_completo(c, mid)
            if not m: responder("Remédio não encontrado."); return
            ab, plural, emb = unid(m)
            pergunta = {"cq": f"📦 Quantos {plural} vêm nessa {emb}?", "s": f"✏️ Quantos {plural} você tem agora?",
                        "fq": "🧴 Esse frasco dura quantos dias?"}[acao]
            ESPERANDO[chat_id] = {"acao": acao, "med": mid, "msg": msg_id, "ate": datetime.now() + timedelta(minutes=10)}
            responder()
            mostrar((f"{pergunta}\n<b>{escape(com_mg(m))}</b> · <i>{escape(m['pessoa'])}</i>\n\nResponda com um número (ex.: 12).",
                     [[_bt("✖ Cancelar", f"e:x:{mid}")]]))
            return
        responder(toast)
        mostrar(tela_estoque_med(mid, aviso, desfazer))
    else: responder()

def tratar_resposta_estoque(chat_id, msg, texto):
    """Resposta digitada a uma pergunta do menu (quantidade, tamanho da caixa ou dias do frasco)."""
    est = ESPERANDO.get(chat_id)
    if not est: return
    if datetime.now() > est["ate"]: ESPERANDO.pop(chat_id, None); return
    try: valor = float(texto.replace(",", ".").strip())
    except ValueError:
        tg("sendMessage", chat_id=chat_id, text="Não entendi. Responda só com um número, por exemplo: 12"); return
    acao, mid = est["acao"], est["med"]
    if (acao == "s" and valor < 0) or (acao == "cq" and valor <= 0) or (acao == "fq" and valor < 1):
        tg("sendMessage", chat_id=chat_id, text="Esse número não serve aqui. Tente de novo."); return
    ESPERANDO.pop(chat_id, None)
    if acao == "s": aviso, desfazer = estoque_definir(mid, valor)
    elif acao == "cq": aviso, desfazer = estoque_somar(mid, valor, caixa=True)
    else: aviso, desfazer = estoque_frasco(mid, int(round(valor)))
    tela = tela_estoque_med(mid, aviso, desfazer)
    if tela:
        try: tg("editMessageText", chat_id=chat_id, message_id=est["msg"], parse_mode="HTML", text=tela[0], reply_markup={"inline_keyboard": tela[1]})
        except Exception as e: print("Erro Telegram (menu):", e)
    try: tg("deleteMessage", chat_id=chat_id, message_id=msg.get("message_id"))  # tira a resposta digitada do chat
    except Exception: pass

def comando_doses(chat_id):
    """/doses: doses de hoje (✅ tomada · ⏳ falta · ❌ não tomei), uma mensagem por pessoa e período, com fotos."""
    hoje = date.today()
    with db() as c:
        ms = [dict(m) for m in c.execute(
            "SELECT m.*, p.nome pessoa FROM meds m JOIN pessoas p ON p.id=m.pessoa_id WHERE m.ativo=1 AND m.horarios!=''")]
        regs = {(r["med_id"], r["quando"]): r["status"] for r in c.execute(
            "SELECT med_id, quando, status FROM doses WHERE quando>=?", (hoje.isoformat(),))}
    periodos = {"manha": "🌅 Manhã", "tarde": "☀️ Tarde", "noite": "🌙 Noite"}
    grupos = {}  # (pessoa, período) -> [(hora, remédio, marca)]
    for m in ms:
        fim = fim_trat(m)
        desde = max(datetime.fromisoformat(m["posologia_desde"] or m["criado_em"]), datetime.fromisoformat(m["inicio"]))
        for h in horas(m):
            q = datetime.combine(hoje, datetime.strptime(h, "%H:%M").time())
            if q < desde or (fim and q >= fim): continue
            st = regs.get((m["id"], q.isoformat(timespec="minutes")))
            marca = "❌" if st == "esquecida" else "✅" if st else "⏳"
            per = "manha" if h < "12:00" else "tarde" if h < "18:00" else "noite"
            grupos.setdefault((m["pessoa"], per), []).append((h, m, marca))
    if not grupos:
        tg("sendMessage", chat_id=chat_id, text="Nenhuma dose programada para hoje."); return
    for (pessoa, per) in sorted(grupos, key=lambda k: (k[0].casefold(), list(periodos).index(k[1]))):
        itens = sorted(grupos[(pessoa, per)], key=lambda t: (t[0], t[1]["nome"]))
        linhas = [f"{periodos[per]} · hoje", f"<i>{escape(pessoa)}</i>", ""]
        linhas += [f"{marca} <b>{h}</b> · {ICONE.get(m.get('unidade'), '💊')} {escape(com_mg(m))} · {qtd_txt(m)}" for h, m, marca in itens]
        enviar_lista_com_fotos(chat_id, "\n".join(linhas), [m for _, m, _ in itens])

def tratar_mensagem(msg):
    """Comandos de texto: /doses e /compras (listas com fotos) e /tomei e /naotomei, que se aplicam a todas as doses cujo lembrete já foi enviado e ainda não foi respondido (últimas 24 h)."""
    chat_id = str((msg.get("chat") or {}).get("id", ""))
    if chat_id not in telegram_chat_ids(): return
    texto = (msg.get("text") or "").strip()
    if not texto.startswith("/"):
        if chat_id in ESPERANDO: tratar_resposta_estoque(chat_id, msg, texto)
        return
    ESPERANDO.pop(chat_id, None)  # um comando novo cancela a pergunta pendente
    comando = texto.split()[0][1:].split("@")[0].lower()  # "/tomei@MeuBot" também vale
    if comando in ("doses", "compras", "estoque"):
        argumentos = texto.split(None, 1)[1] if len(texto.split(None, 1)) > 1 else ""
        try:
            if comando == "estoque": comando_estoque(chat_id, argumentos)
            else: (comando_doses if comando == "doses" else comando_compras)(chat_id)
        except Exception as e:
            print(f"Erro Telegram (/{comando}):", e)
            try: tg("sendMessage", chat_id=chat_id, text="Não consegui montar essa lista agora. Tente de novo em instantes.")
            except Exception: pass
        return
    acao = COMANDOS.get(comando)
    if not acao:  # comando que não existe (ou erro de digitação): responde em vez de ficar mudo
        try: tg("sendMessage", chat_id=chat_id, text=AJUDA_COMANDOS)
        except Exception as e: print("Erro Telegram (resposta ao comando):", e)
        return
    limite = (datetime.now() - timedelta(hours=24)).isoformat(timespec="minutes")
    with db() as c:
        pendentes = [(r["pessoa_id"], r["quando"], r["nome"]) for r in c.execute(
            """SELECT e.pessoa_id, e.quando, p.nome FROM telegram_lembrete_estado e JOIN pessoas p ON p.id=e.pessoa_id
               WHERE e.respondido=0 AND e.primeiro_em IS NOT NULL AND e.quando>=? ORDER BY e.quando, p.nome""", (limite,))]
    feitos = [f"• {quando[11:]} · {escape(nome)}" for pid, quando, nome in pendentes
              if tratar_clique({"data": f"{acao}|{pid}|{quando}", "message": {"chat": {"id": chat_id}}})]
    if not feitos: resposta = "Nenhuma dose pendente 👍"
    elif acao == "ok": resposta = "✅ Marquei como <b>tomado</b>:\n" + "\n".join(feitos)
    else: resposta = "❌ Marquei como <b>não tomado</b>:\n" + "\n".join(feitos)
    try: tg("sendMessage", chat_id=chat_id, text=resposta, parse_mode="HTML")
    except Exception as e: print("Erro Telegram (resposta ao comando):", e)

def escutar_telegram():
    """Fica esperando os cliques nos botões e os comandos /tomei e /naotomei (roda em segundo plano)."""
    offset = int(ler_estado("telegram_offset", "0") or 0)
    avisou_conflito = False
    try: print("Telegram: escutando os cliques como @" + tg("getMe")["result"]["username"])
    except Exception as e: print("Erro Telegram (getMe, confira o TELEGRAM_TOKEN):", e)
    try: tg("setMyCommands", commands=COMANDOS_MENU)  # aparece no menu "/" do chat
    except Exception as e: print("Erro Telegram (setMyCommands):", e)
    while True:
        try:
            r = tg("getUpdates", _http_timeout=35, offset=offset, timeout=25, allowed_updates=["callback_query", "message"])
            avisou_conflito = False
            for u in r.get("result", []):
                offset = u["update_id"] + 1
                salvar_estado("telegram_offset", offset)
                if "callback_query" in u:
                    print("Telegram: clique recebido:", u["callback_query"].get("data"))
                    try:
                        tratar_clique(u["callback_query"])
                    except Exception as e:
                        print("Erro Telegram (tratar_clique):", e)
                elif "message" in u:
                    try:
                        tratar_mensagem(u["message"])
                    except Exception as e:
                        print("Erro Telegram (tratar_mensagem):", e)
        except Exception as e:
            if "409" in str(e):  # dois programas lendo o mesmo bot: um rouba os cliques do outro
                if not avisou_conflito:
                    print("Telegram: OUTRO programa está lendo os cliques deste bot (outro 'python app.py' aberto?). Feche os outros. Detalhe:", e)
                avisou_conflito = True
            else:
                print("Erro Telegram (escuta):", e)
            time.sleep(10)

escuta = None

def garantir_escuta():
    """Liga a escuta dos cliques e a religa sozinha se ela parar por algum motivo."""
    global escuta, trabalhador_lembretes
    if trabalhador_lembretes is None or not trabalhador_lembretes.is_alive():
        trabalhador_lembretes = threading.Thread(target=enviar_lembretes_em_fila, daemon=True)
        trabalhador_lembretes.start()
    if E("TELEGRAM_TOKEN") and telegram_chat_ids() and (escuta is None or not escuta.is_alive()):
        escuta = threading.Thread(target=escutar_telegram, daemon=True); escuta.start()

# ---------- catálogo de nomes (dados abertos da Anvisa) ----------
def importar():
    raw = open(CSV, "rb").read()
    try: txt = raw.decode("utf-8-sig")
    except UnicodeDecodeError: txt = raw.decode("latin-1")
    vistos = set()
    for x in csv.DictReader(io.StringIO(txt), delimiter=";"):
        x = {k.strip().upper(): (v or "").strip() for k, v in x.items() if k}
        if x.get("NOME_PRODUTO"): vistos.add((x["NOME_PRODUTO"], x.get("PRINCIPIO_ATIVO", "")))
    with db() as c:
        c.execute("DELETE FROM catalogo"); c.executemany("INSERT INTO catalogo VALUES(?,?,?,?)", [(n, p, norm(n), norm(p)) for n, p in vistos])
    return len(vistos)

@app.get("/api/buscar")
def buscar():
    q = request.args.get("q", "").strip()
    with db() as c:
        total = c.execute("SELECT COUNT(*) FROM catalogo").fetchone()[0]
        n = norm(q)  # sem acento e sem maiúsculas, então "losartana potassica" acha "LOSARTANA POTÁSSICA"
        r = c.execute("""SELECT nome, principio FROM catalogo WHERE nome_n LIKE ? OR principio_n LIKE ?
            ORDER BY (nome_n LIKE ?) DESC, (nome_n = principio_n) DESC, nome LIMIT 40""",
            ("%" + n + "%", "%" + n + "%", n + "%")).fetchall() if len(n) >= 2 else []
    return jsonify(itens=[dict(x) for x in r], catalogo=total)

@app.post("/api/catalogo/atualizar")
def atualizar():
    try:
        rq = urllib.request.Request(CSV_URL, headers={"User-Agent": "Mozilla/5.0"})
        dados = urllib.request.urlopen(rq, timeout=180).read()
        open(CSV, "wb").write(dados)
    except Exception as e:
        return jsonify(erro=f"Não consegui baixar ({e}). Baixe o CSV de medicamentos em dados.anvisa.gov.br e salve como {CSV}; depois clique de novo."), 502
    return jsonify(n=importar())

# ---------- rotas ----------
@app.get("/")
def home(): return send_from_directory("static", "index.html")

@app.get("/api/dados")
def dados():
    with db() as c:
        ps = [dict(p) for p in c.execute("SELECT * FROM pessoas")]
        for p in ps:
            p["meds"] = [resumo(m) for m in c.execute("SELECT * FROM meds WHERE pessoa_id=? ORDER BY ativo DESC, nome", (p["id"],))]
    return jsonify(ps)

@app.get("/api/config")
def config():
    return jsonify(limite_dias=LIMITE)

@app.get("/api/doses")
def doses():
    lim = (datetime.now() - timedelta(days=3)).isoformat()
    with db() as c:
        r = c.execute("""SELECT d.*, m.nome med, m.mg, p.id pessoa_id, p.nome pessoa FROM doses d JOIN meds m ON m.id=d.med_id
            JOIN pessoas p ON p.id=m.pessoa_id WHERE d.quando>=? ORDER BY d.quando DESC""", (lim,))
        return jsonify([dict(x) for x in r])

@app.post("/api/pessoas")
def add_pessoa():
    with db() as c: c.execute("INSERT INTO pessoas(nome) VALUES(?)", (request.json["nome"],))
    return jsonify(ok=1)

@app.delete("/api/pessoas/<int:i>")
def del_pessoa(i):
    with db() as c: c.execute("DELETE FROM pessoas WHERE id=?", (i,))
    return jsonify(ok=1)

@app.post("/api/meds")
def add_med():
    j = request.json; hoje = date.today(); dur = int(j["duracao_dias"]) if j.get("duracao_dias") else None
    if j.get("ate"):
        dur = (date.fromisoformat(j["ate"]) - hoje).days + 1
        if dur < 1: return jsonify(erro="A data final precisa ser hoje ou depois."), 400
    with db() as c:
        c.execute("INSERT INTO meds(pessoa_id,nome,mg,unidade,inicio,duracao_dias,criado_em) VALUES(?,?,?,?,?,?,?)",
                  (j["pessoa_id"], j["nome"].strip(), (j.get("mg") or "").strip(),
                   j.get("unidade") if j.get("unidade") in ("comprimido", "gota", "ml", "jato", "unidade") else "comprimido",
                   hoje.isoformat(), dur, datetime.now().isoformat()))
    return jsonify(ok=1)

@app.post("/api/meds/<int:i>/posologia")
def posologia(i):
    j = request.json
    try: hs = sorted({datetime.strptime(h.strip(), "%H:%M").strftime("%H:%M") for h in j["horarios"].split(",") if h.strip()})
    except ValueError: return jsonify(erro="Use horários assim: 08:00,20:00"), 400
    if not hs: return jsonify(erro="Informe ao menos um horário."), 400
    with db() as c:
        c.execute("UPDATE meds SET dose=?, horarios=?, posologia_desde=? WHERE id=?",
                  (float(j["dose"]), ",".join(hs), datetime.now().isoformat(), i))
    processar(); return jsonify(ok=1)

@app.post("/api/meds/<int:i>/duracao")
def duracao(i):
    """Ajusta a duração do tratamento: em dias, até uma data, ou volta a ser contínuo. Conta a partir do início."""
    j = request.json
    with db() as c:
        m = c.execute("SELECT * FROM meds WHERE id=?", (i,)).fetchone()
        if not m: return jsonify(erro="Remédio não encontrado."), 404
        ja_acabou = (fim_trat(m) is not None) and datetime.now() >= fim_trat(m)
        inicio = date.fromisoformat(m["inicio"][:10])
        try:
            if j.get("continuo"): dur = None
            elif j.get("ate"): dur = (date.fromisoformat(j["ate"]) - inicio).days + 1
            else: dur = int(j["dias"])
        except (ValueError, KeyError, TypeError):
            return jsonify(erro="Informe a duração em dias ou uma data final."), 400
        if dur is not None and dur < 1:
            return jsonify(erro="A duração precisa terminar no dia do início ou depois."), 400
        c.execute("UPDATE meds SET duracao_dias=? WHERE id=?", (dur, i))
        # se o tratamento tinha sido encerrado por acabar o prazo e agora ganhou mais dias, volta a ficar ativo
        novo_fim = datetime.fromisoformat(m["inicio"]) + timedelta(days=dur) if dur else None
        if ja_acabou and (novo_fim is None or datetime.now() < novo_fim):
            c.execute("UPDATE meds SET ativo=1 WHERE id=?", (i,))
    processar(); return jsonify(ok=1)

@app.post("/api/meds/<int:i>/estoque")
def estoque(i):
    with db() as c: c.execute("UPDATE meds SET estoque=? WHERE id=?", (float(request.json["qtd"]), i))
    return jsonify(ok=1)

@app.post("/api/meds/<int:i>/frasco")
def novo_frasco(i):
    """Colírio: começa um frasco novo hoje e diz quantos dias ele dura."""
    dias = int(request.json["dias"])
    if dias < 1: return jsonify(erro="Informe quantos dias o frasco dura (1 ou mais)."), 400
    with db() as c: c.execute("UPDATE meds SET frasco_desde=?, dias_frasco=?, acabando=0 WHERE id=?", (date.today().isoformat(), dias, i))
    return jsonify(ok=1)

@app.post("/api/meds/<int:i>/acabando")
def acabando(i):
    with db() as c: c.execute("UPDATE meds SET acabando=? WHERE id=?", (int(request.json["acabando"]), i))
    return jsonify(ok=1)

@app.post("/api/meds/<int:i>/caixa")
def add_caixa(i):
    q = float(request.json["qtd"])
    with db() as c: c.execute("UPDATE meds SET estoque=estoque+?, comp_por_caixa=? WHERE id=?", (q, int(q), i))
    return jsonify(ok=1)

TIPOS_FOTO = {"image/jpeg": "jpg", "image/png": "png", "image/webp": "webp"}
MAX_FOTO = 8_000_000

def gravar_foto(i, dados, ext):
    if len(dados) > MAX_FOTO: return jsonify(erro="Imagem grande demais (máximo 8 MB)."), 400
    for antigo in glob.glob(f"static/fotos/{i}.*"): os.remove(antigo)  # só uma foto por remédio
    open(f"static/fotos/{i}.{ext}", "wb").write(dados)
    with db() as c: c.execute("UPDATE meds SET foto=? WHERE id=?", (f"/static/fotos/{i}.{ext}?v={int(time.time())}", i))
    return jsonify(ok=1)

@app.post("/api/meds/<int:i>/foto")
def foto(i):
    """Foto enviada pelo navegador (arquivo escolhido ou imagem colada com Ctrl+V)."""
    f = request.files.get("foto"); ext = f.filename.rsplit(".", 1)[-1].lower().replace("jpeg", "jpg") if f and "." in f.filename else ""
    if ext not in ("jpg", "png", "webp"): return jsonify(erro="Use uma imagem JPG, PNG ou WEBP."), 400
    return gravar_foto(i, f.read(), ext)

@app.post("/api/meds/<int:i>/foto-url")
def foto_url(i):
    """Baixa a imagem de um link e guarda no computador."""
    url = (request.json.get("url") or "").strip()
    if not url.startswith(("http://", "https://")): return jsonify(erro="Cole um link que comece com http:// ou https://"), 400
    try:
        rq = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(rq, timeout=20) as r:
            tipo = r.headers.get_content_type(); dados = r.read(MAX_FOTO + 1)
    except Exception as e:
        return jsonify(erro=f"Não consegui baixar a imagem ({e})."), 502
    if tipo not in TIPOS_FOTO:
        return jsonify(erro="Esse link não é de uma imagem JPG, PNG ou WEBP. Dica: clique na imagem com o botão direito e escolha 'Copiar endereço da imagem' (ou 'Copiar imagem' e use Ctrl+V)."), 400
    return gravar_foto(i, dados, TIPOS_FOTO[tipo])

@app.post("/api/meds/<int:i>/ativo")
def ativo(i):
    with db() as c: c.execute("UPDATE meds SET ativo=? WHERE id=?", (int(request.json["ativo"]), i))
    return jsonify(ok=1)

@app.delete("/api/meds/<int:i>")
def del_med(i):
    with db() as c: c.execute("DELETE FROM meds WHERE id=?", (i,))
    return jsonify(ok=1)

@app.post("/api/doses/<int:i>/alternar")
def alternar(i):
    """'Dose esquecida': devolve os comprimidos ao estoque (ou desconta de novo se desfeito)."""
    with db() as c:
        d = c.execute("SELECT * FROM doses WHERE id=?", (i,)).fetchone()
        mudar_dose(c, i, "esquecida" if d["status"] == "tomada" else "tomada")
    return jsonify(ok=1)

@app.post("/api/alertas/testar")
def testar(): return jsonify(msgs=alertas())

if __name__ == "__main__":
    with db() as c: vazio = c.execute("SELECT COUNT(*) FROM catalogo").fetchone()[0] == 0
    if vazio and os.path.exists(CSV): importar()
    s = BackgroundScheduler(job_defaults={"misfire_grace_time": 120, "coalesce": True})
    s.add_job(processar, "interval", minutes=1)
    s.add_job(alertas_diarios, "cron", hour=9, max_instances=1)
    s.add_job(alertas_diarios, "interval", minutes=5, max_instances=1)
    s.add_job(lembretes, "interval", minutes=1, max_instances=1)
    s.add_job(garantir_escuta, "interval", minutes=1)
    s.start(); processar(); garantir_escuta()
    threading.Thread(target=alertas_diarios, daemon=True).start()
    app.run(host="0.0.0.0", port=5000, use_reloader=False)