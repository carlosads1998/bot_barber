import os
import re
import json
import uuid
from datetime import datetime, date, timedelta
from zoneinfo import ZoneInfo
from urllib.parse import quote
import httpx
from fastapi import FastAPI, Request, Response, HTTPException
from fastapi.responses import HTMLResponse
from pydantic import BaseModel

app = FastAPI()

# ================= CONFIGURAÇÕES =================
NOME_BARBEARIA = "Guedes Barber"
VERIFY_TOKEN = "barber_bot_token_123"
DEFAULT_WHATSAPP_TOKEN = "COLE_SEU_TOKEN_AQUI"
DEFAULT_PHONE_NUMBER_ID = "1461773420362430"
TELEFONE_BARBEIRO = "5584992359188"

GOOGLE_CALENDAR_CREDENTIALS = os.getenv("GOOGLE_CALENDAR_CREDENTIALS", "google_credentials.json")
GOOGLE_CALENDAR_ID = os.getenv("GOOGLE_CALENDAR_ID", "primary")
TIMEZONE = "America/Fortaleza"
FUSO_BR = ZoneInfo(TIMEZONE)

ARQUIVO_AGENDA = "agenda_barbeiro.json"
ARQUIVO_CLIENTES = "clientes_barbearia.json"
user_sessions = {}

GRADE_SEMANA = [
    "09:00", "09:30", "10:00", "10:30", "11:00", "11:30",
    "14:00", "14:30", "15:00", "15:30", "16:00", "16:30", "17:00"
]
GRADE_SABADO = [
    "09:00", "09:30", "10:00", "10:30", "11:00", "11:30"
]
FECHAMENTO_SABADO_MIN = 12 * 60  # 12:00

SERVICOS = {
    "srv_corte": {"nome": "Corte", "preco": 40, "duracao": 30},
    "srv_barba": {"nome": "Barba", "preco": 40, "duracao": 15},
    "srv_combo": {"nome": "Corte + Barba", "preco": 70, "duracao": 50},
}

DIAS_SEMANA_PT = ["Segunda", "Terça", "Quarta", "Quinta", "Sexta", "Sábado", "Domingo"]
MAPA_DIAS_TEXTO = {
    "segunda": 0, "seg": 0,
    "terca": 1, "terça": 1, "ter": 1,
    "quarta": 2, "qua": 2,
    "quinta": 3, "qui": 3,
    "sexta": 4, "sex": 4,
    "sabado": 5, "sábado": 5, "sab": 5,
    "domingo": 6, "dom": 6,
}


# ================= HELPERS DE FUSO HORÁRIO =================
def agora_br() -> datetime:
    return datetime.now(FUSO_BR)


def hoje_br() -> date:
    return agora_br().date()


# ================= PERSISTÊNCIA JSON =================
def ler_json(caminho: str, padrao):
    if not os.path.exists(caminho):
        return padrao
    try:
        with open(caminho, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return padrao


def salvar_json(caminho: str, dados):
    with open(caminho, "w", encoding="utf-8") as f:
        json.dump(dados, f, ensure_ascii=False, indent=2)


def normalizar_numero_br(numero: str) -> str:
    digits = re.sub(r"\D", "", numero)
    if digits.startswith("55") and len(digits) == 12:
        return f"{digits[:4]}9{digits[4:]}"
    return digits


def obter_nome_cliente(telefone: str) -> str | None:
    clientes = ler_json(ARQUIVO_CLIENTES, {})
    return clientes.get(normalizar_numero_br(telefone))


def salvar_nome_cliente(telefone: str, nome: str):
    clientes = ler_json(ARQUIVO_CLIENTES, {})
    clientes[normalizar_numero_br(telefone)] = nome.strip().title()
    salvar_json(ARQUIVO_CLIENTES, clientes)


# ================= DATAS E HORÁRIOS =================
def para_minutos(hhmm: str) -> int:
    h, m = map(int, hhmm.split(":"))
    return h * 60 + m


def de_minutos(total: int) -> str:
    return f"{total // 60:02d}:{total % 60:02d}"


def formatar_data_br(data_iso: str) -> str:
    dt = date.fromisoformat(data_iso)
    hoje = hoje_br()
    if dt == hoje:
        return f"Hoje ({dt.strftime('%d/%m')})"
    if dt == hoje + timedelta(days=1):
        return f"Amanhã ({dt.strftime('%d/%m')})"
    return f"{DIAS_SEMANA_PT[dt.weekday()]} ({dt.strftime('%d/%m')})"


def interpretar_data(texto: str) -> tuple[str | None, str | None]:
    """Retorna (data_iso, mensagem_erro)."""
    limpo = texto.strip().lower()
    hoje = hoje_br()
    dt_escolhida = None

    if limpo in ["dt_hoje", "hoje"]:
        dt_escolhida = hoje
    elif limpo in ["dt_amanha", "amanha", "amanhã"]:
        dt_escolhida = hoje + timedelta(days=1)
    elif limpo.startswith("dt_") and len(limpo) == 13:
        try:
            dt = date.fromisoformat(limpo[3:])
            if dt >= hoje:
                dt_escolhida = dt
        except ValueError:
            return None, None
    else:
        for palavra, idx_semana in MAPA_DIAS_TEXTO.items():
            if palavra in limpo:
                dias_frente = (idx_semana - hoje.weekday()) % 7
                if dias_frente == 0:
                    dias_frente = 7
                dt_escolhida = hoje + timedelta(days=dias_frente)
                break

        if dt_escolhida is None:
            m = re.search(r"\b(\d{1,2})/(\d{1,2})(?:/(\d{2,4}))?\b", limpo)
            if m:
                dia, mes = int(m.group(1)), int(m.group(2))
                ano = int(m.group(3)) if m.group(3) else hoje.year
                if ano < 100:
                    ano += 2000
                try:
                    dt = date(ano, mes, dia)
                    if dt < hoje and not m.group(3):
                        dt = date(ano + 1, mes, dia)
                    if dt >= hoje:
                        dt_escolhida = dt
                except ValueError:
                    return None, None

    if dt_escolhida is None:
        return None, None

    if dt_escolhida.weekday() == 6:
        return None, (
            f"Aos *domingos* a *{NOME_BARBEARIA}* não funciona. 💈\n"
            f"Escolha um dos botões acima ou digite outra data (ex: *segunda* ou *15/12*)."
        )

    return dt_escolhida.isoformat(), None


def normalizar_horario(texto: str) -> str | None:
    limpo = texto.strip().lower()
    if limpo.startswith("hr_"):
        limpo = limpo[3:]

    match = re.search(r"\b(\d{1,2})(?:\s*(?::|h|\.)\s*(\d{2})|\s*(?:h|hs|hr|hrs|hora|horas))?\b", limpo)
    if not match:
        return None

    hora = int(match.group(1))
    minuto = int(match.group(2)) if match.group(2) is not None else 0

    if 0 <= hora <= 23 and 0 <= minuto <= 59:
        return f"{hora:02d}:{minuto:02d}"
    return None


def horarios_livres_para_servico(duracao_min: int, data_str: str) -> list[str]:
    dt = date.fromisoformat(data_str)
    dia_semana = dt.weekday()

    if dia_semana == 6:  # Domingo fechado
        return []

    grade = GRADE_SABADO if dia_semana == 5 else GRADE_SEMANA

    agora = agora_br()
    hoje_str = agora.date().isoformat()
    agora_min = agora.hour * 60 + agora.minute + 15

    agendamentos = [a for a in ler_json(ARQUIVO_AGENDA, []) if a.get("data") == data_str]

    livres = []
    for inicio_str in grade:
        ini = para_minutos(inicio_str)
        fim = ini + duracao_min

        if dia_semana == 5 and fim > FECHAMENTO_SABADO_MIN:
            continue

        if data_str == hoje_str and ini <= agora_min:
            continue

        conflito = False
        for ag in agendamentos:
            ag_ini = para_minutos(ag["inicio"])
            ag_fim = para_minutos(ag["fim"])
            if ini < ag_fim and fim > ag_ini:
                conflito = True
                break

        if not conflito:
            livres.append(inicio_str)

    return livres


# ================= GOOGLE CALENDAR AUTOMÁTICO + LINK =================
def gerar_link_google_agenda(ag: dict) -> str:
    data_limpa = ag["data"].replace("-", "")
    ini_limpo = ag["inicio"].replace(":", "") + "00"
    fim_limpo = ag["fim"].replace(":", "") + "00"
    titulo = quote(f"💈 {ag['servico']} - {ag['cliente_nome']} ({NOME_BARBEARIA})")
    detalhes = quote(
        f"Barbearia: {NOME_BARBEARIA}\n"
        f"Cliente: {ag['cliente_nome']} (+{ag['cliente']})\n"
        f"Serviço: {ag['servico']} (R$ {ag['preco']},00)\n"
        f"Duração: {ag['duracao']} min"
    )
    return (
        f"https://calendar.google.com/calendar/render?action=TEMPLATE"
        f"&text={titulo}&dates={data_limpa}T{ini_limpo}/{data_limpa}T{fim_limpo}"
        f"&details={detalhes}"
    )


def criar_evento_google_calendar_api(ag: dict) -> str | None:
    if not os.path.exists(GOOGLE_CALENDAR_CREDENTIALS):
        return None
    try:
        from google.oauth2 import service_account
        from googleapiclient.discovery import build

        creds = service_account.Credentials.from_service_account_file(
            GOOGLE_CALENDAR_CREDENTIALS,
            scopes=["https://www.googleapis.com/auth/calendar"],
        )
        service = build("calendar", "v3", credentials=creds)
        evento = {
            "summary": f"💈 {ag['servico']} - {ag['cliente_nome']} ({NOME_BARBEARIA})",
            "description": (
                f"Barbearia: {NOME_BARBEARIA}\n"
                f"Cliente: {ag['cliente_nome']} (+{ag['cliente']})\n"
                f"Serviço: {ag['servico']} (R$ {ag['preco']},00)\n"
                f"Duração: {ag['duracao']} min"
            ),
            "start": {"dateTime": f"{ag['data']}T{ag['inicio']}:00", "timeZone": TIMEZONE},
            "end": {"dateTime": f"{ag['data']}T{ag['fim']}:00", "timeZone": TIMEZONE},
        }
        criado = service.events().insert(calendarId=GOOGLE_CALENDAR_ID, body=evento).execute()
        return criado.get("id")
    except Exception as e:
        print("Aviso Google Calendar API:", e)
        return None


def remover_evento_google_calendar_api(google_event_id: str | None):
    if not google_event_id or not os.path.exists(GOOGLE_CALENDAR_CREDENTIALS):
        return
    try:
        from google.oauth2 import service_account
        from googleapiclient.discovery import build

        creds = service_account.Credentials.from_service_account_file(
            GOOGLE_CALENDAR_CREDENTIALS,
            scopes=["https://www.googleapis.com/auth/calendar"],
        )
        service = build("calendar", "v3", credentials=creds)
        service.events().delete(calendarId=GOOGLE_CALENDAR_ID, eventId=google_event_id).execute()
    except Exception as e:
        print("Aviso ao remover evento Google Calendar:", e)


# ================= PAYLOADS WHATSAPP =================
async def send_whatsapp_message(payload: dict):
    token = os.getenv("WHATSAPP_TOKEN") or DEFAULT_WHATSAPP_TOKEN
    phone_number_id = os.getenv("PHONE_NUMBER_ID") or DEFAULT_PHONE_NUMBER_ID
    url = f"https://graph.facebook.com/v25.0/{phone_number_id}/messages"
    headers = {
        "Authorization": f"Bearer {token}",
        "Content-Type": "application/json",
    }
    async with httpx.AsyncClient(timeout=15.0) as client:
        resp = await client.post(url, json=payload, headers=headers)
        print("Status Meta:", resp.status_code, resp.text)


def build_buttons(to: str, body_text: str, buttons: list[tuple[str, str]]) -> dict:
    limited_buttons = buttons[:3]
    return {
        "messaging_product": "whatsapp",
        "to": normalizar_numero_br(to),
        "type": "interactive",
        "interactive": {
            "type": "button",
            "body": {"text": body_text},
            "action": {
                "buttons": [
                    {"type": "reply", "reply": {"id": btn_id, "title": title[:20]}}
                    for btn_id, title in limited_buttons
                ]
            },
        },
    }


def build_list(to: str, body_text: str, button_label: str, section_title: str, rows: list[tuple[str, str, str]]) -> dict:
    return {
        "messaging_product": "whatsapp",
        "to": normalizar_numero_br(to),
        "type": "interactive",
        "interactive": {
            "type": "list",
            "body": {"text": body_text},
            "action": {
                "button": button_label[:20],
                "sections": [
                    {
                        "title": section_title[:24],
                        "rows": [
                            {"id": row_id, "title": title[:24], "description": desc[:72]}
                            for row_id, title, desc in rows[:10]
                        ],
                    }
                ],
            },
        },
    }


def build_text(to: str, text: str) -> dict:
    return {
        "messaging_product": "whatsapp",
        "to": normalizar_numero_br(to),
        "type": "text",
        "text": {"body": text},
    }


# ================= GESTÃO DE AGENDAMENTOS =================
def registrar_agendamento(cliente: str, cliente_nome: str, servico_info: dict, data_str: str, inicio_str: str) -> dict:
    ini_min = para_minutos(inicio_str)
    fim_str = de_minutos(ini_min + servico_info["duracao"])

    novo = {
        "id": str(uuid.uuid4())[:8],
        "data": data_str,
        "data_formatada": formatar_data_br(data_str),
        "inicio": inicio_str,
        "fim": fim_str,
        "servico": servico_info["nome"],
        "preco": servico_info["preco"],
        "duracao": servico_info["duracao"],
        "cliente": normalizar_numero_br(cliente),
        "cliente_nome": cliente_nome,
    }
    novo["link_google_agenda"] = gerar_link_google_agenda(novo)
    google_id = criar_evento_google_calendar_api(novo)
    if google_id:
        novo["google_event_id"] = google_id
        novo["sincronizado_google"] = True
    else:
        novo["sincronizado_google"] = False

    lista = ler_json(ARQUIVO_AGENDA, [])
    lista.append(novo)
    salvar_json(ARQUIVO_AGENDA, lista)
    return novo


def buscar_agendamentos_futuros_cliente(cliente: str) -> list[dict]:
    tel_norm = normalizar_numero_br(cliente)
    agora = agora_br()
    hoje_str = agora.date().isoformat()
    agora_min = agora.hour * 60 + agora.minute

    ativos = []
    for ag in ler_json(ARQUIVO_AGENDA, []):
        if ag.get("cliente") != tel_norm:
            continue
        if ag["data"] > hoje_str or (ag["data"] == hoje_str and para_minutos(ag["inicio"]) >= agora_min):
            ativos.append(ag)
    return ativos


def cancelar_agendamento_por_id(ag_id: str) -> dict | None:
    lista = ler_json(ARQUIVO_AGENDA, [])
    encontrado = None
    nova_lista = []
    for ag in lista:
        if ag.get("id") == ag_id:
            encontrado = ag
        else:
            nova_lista.append(ag)

    if encontrado:
        salvar_json(ARQUIVO_AGENDA, nova_lista)
        remover_evento_google_calendar_api(encontrado.get("google_event_id"))
    return encontrado


# ================= MÁQUINA DE ESTADOS DA CONVERSA =================
def tela_escolher_servico(sender: str, nome: str) -> dict:
    chave_sessao = normalizar_numero_br(sender)
    user_sessions[chave_sessao] = {"step": "escolhendo_servico"}
    menu_servicos = [
        ("srv_corte", "Corte - R$ 40"),
        ("srv_barba", "Barba - R$ 40"),
        ("srv_combo", "Corte + Barba R$ 70"),
    ]
    texto = (
        f"Olá, *{nome}*! Bem-vindo à *{NOME_BARBEARIA}* 💈\n"
        f"Escolha o serviço desejado:\n"
        f"• *Corte:* R$ 40,00 (30 min)\n"
        f"• *Barba:* R$ 40,00 (15 min)\n"
        f"• *Corte + Barba:* R$ 70,00 (50 min)\n\n"
        f"_(Seg a Sex: 09h–17h • Sáb: 09h–12h • Dom: Fechado)_\n"
        f"_(Para desmarcar um horário, envie *cancelar*)_"
    )
    return build_buttons(sender, texto, menu_servicos)


def tela_escolher_data(sender: str, srv_id: str) -> dict:
    chave_sessao = normalizar_numero_br(sender)
    srv = SERVICOS[srv_id]
    user_sessions[chave_sessao] = {"step": "escolhendo_data", "servico_id": srv_id}

    dias_validos = []
    candidato = hoje_br()
    while len(dias_validos) < 3:
        if candidato.weekday() != 6:  # Pula domingos
            dias_validos.append(candidato)
        candidato += timedelta(days=1)

    botoes_dias = [
        (f"dt_{d.isoformat()}", formatar_data_br(d.isoformat()))
        for d in dias_validos
    ]
    return build_buttons(
        sender,
        f"Serviço: *{srv['nome']}* (R$ {srv['preco']},00 • {srv['duracao']} min).\n"
        f"Para qual dia você deseja agendar?\n\n"
        f"_(Clique abaixo ou digite outra data, ex: 15/12 ou sexta)_",
        botoes_dias,
    )


def tela_escolher_horario(sender: str, srv_id: str, data_str: str) -> dict:
    chave_sessao = normalizar_numero_br(sender)
    srv = SERVICOS[srv_id]
    livres = horarios_livres_para_servico(srv["duracao"], data_str)
    data_label = formatar_data_br(data_str)

    if not livres:
        user_sessions[chave_sessao] = {"step": "escolhendo_data", "servico_id": srv_id}
        return build_text(
            sender,
            f"Poxa! Não há mais horários livres em *{data_label}* para *{srv['nome']}* ({srv['duracao']} min).\n"
            f"Digite outra data (ex: *amanhã* ou *15/12*) ou envie *oi* para recomeçar.",
        )

    user_sessions[chave_sessao] = {"step": "escolhendo_horario", "servico_id": srv_id, "data": data_str}

    linhas = []
    for h in livres[:10]:
        fim_h = de_minutos(para_minutos(h) + srv["duracao"])
        linhas.append((f"hr_{h}", f"⏰ {h}", f"{srv['nome']} ({h} às {fim_h})"))

    aviso_extra = ""
    if len(livres) > 10:
        aviso_extra = f"\nOutros horários: {', '.join(livres[10:])}"

    return build_list(
        sender,
        f"Serviço: *{srv['nome']}* (R$ {srv['preco']},00)\n"
        f"Data: *{data_label}*\n"
        f"Toque no botão abaixo para escolher seu horário (ou digite, ex: 10h):{aviso_extra}",
        "Ver horários",
        "Horários disponíveis",
        linhas,
    )


def processar_mensagem(sender: str, raw_input: str) -> tuple[dict, dict | None]:
    chave_sessao = normalizar_numero_br(sender)
    texto_original = raw_input.strip()
    user_input = texto_original.lower()
    session = user_sessions.get(chave_sessao, {"step": "inicio"})
    nome_salvo = obter_nome_cliente(sender)

    # 1. Fluxo de Cancelamento / Reagendamento a qualquer momento
    if user_input in ["cancelar", "desmarcar", "remarcar", "reagendar"]:
        ativos = buscar_agendamentos_futuros_cliente(sender)
        if not ativos:
            return build_text(sender, "Você não possui nenhum agendamento ativo no momento. Envie *oi* para agendar!"), None

        if len(ativos) == 1:
            ag = ativos[0]
            user_sessions[chave_sessao] = {
                "step": "confirmando_cancelamento",
                "ag_id": ag["id"],
                "reagendar": "remarcar" in user_input or "reagendar" in user_input,
            }
            return build_buttons(
                sender,
                f"Encontrei seu agendamento na *{NOME_BARBEARIA}*:\n"
                f"• *Serviço:* {ag['servico']}\n"
                f"• *Data/Hora:* {ag['data_formatada']} às {ag['inicio']}\n\n"
                f"Deseja cancelar este horário?",
                [
                    ("conf_cancelar_sim", "Sim, cancelar"),
                    ("conf_cancelar_nao", "Não, manter"),
                ],
            ), None

        user_sessions[chave_sessao] = {
            "step": "escolhendo_cancelamento",
            "reagendar": "remarcar" in user_input or "reagendar" in user_input,
        }
        linhas = [
            (f"canc_{ag['id']}", f"{ag['data_formatada']} {ag['inicio']}", f"{ag['servico']} (R$ {ag['preco']},00)")
            for ag in ativos[:10]
        ]
        return build_list(sender, "Qual agendamento você deseja cancelar?", "Escolher", "Seus agendamentos", linhas), None

    if session["step"] == "confirmando_cancelamento":
        if user_input == "conf_cancelar_sim":
            removido = cancelar_agendamento_por_id(session["ag_id"])
            quer_reagendar = session.get("reagendar", False)
            user_sessions[chave_sessao] = {"step": "inicio"}
            if not removido:
                return build_text(sender, "Esse agendamento já havia sido cancelado. Envie *oi* para marcar um novo."), None

            msg_barbeiro = build_text(
                TELEFONE_BARBEIRO,
                f"❌ *Agendamento cancelado na {NOME_BARBEARIA}!*\n\n"
                f"• *Cliente:* {removido['cliente_nome']} (+{removido['cliente']})\n"
                f"• *Serviço:* {removido['servico']}\n"
                f"• *Horário liberado:* {removido['data_formatada']} de {removido['inicio']} às {removido['fim']}",
            )
            if quer_reagendar and nome_salvo:
                return tela_escolher_servico(sender, nome_salvo), msg_barbeiro

            return build_text(
                sender,
                f"❌ Agendamento de *{removido['servico']}* ({removido['data_formatada']} às {removido['inicio']}) cancelado com sucesso!\n"
                f"Quando quiser marcar novamente, envie *oi*.",
            ), msg_barbeiro

        user_sessions[chave_sessao] = {"step": "inicio"}
        return build_text(sender, "Tudo certo! Seu horário continua confirmado. 👍"), None

    if session["step"] == "escolhendo_cancelamento" and user_input.startswith("canc_"):
        ag_id = user_input.replace("canc_", "", 1)
        removido = cancelar_agendamento_por_id(ag_id)
        user_sessions[chave_sessao] = {"step": "inicio"}
        if removido:
            msg_barbeiro = build_text(
                TELEFONE_BARBEIRO,
                f"❌ *Agendamento cancelado na {NOME_BARBEARIA}!*\n\n"
                f"• *Cliente:* {removido['cliente_nome']} (+{removido['cliente']})\n"
                f"• *Serviço:* {removido['servico']}\n"
                f"• *Horário liberado:* {removido['data_formatada']} de {removido['inicio']} às {removido['fim']}",
            )
            return build_text(
                sender,
                f"❌ Horário de *{removido['servico']}* ({removido['data_formatada']} às {removido['inicio']}) cancelado!",
            ), msg_barbeiro

    # 2. Comandos de início / reinício
    if user_input in ["oi", "olá", "ola", "agendar", "menu", "início", "inicio"]:
        if not nome_salvo:
            user_sessions[chave_sessao] = {"step": "pedindo_nome"}
            return build_text(sender, f"Olá! Bem-vindo à *{NOME_BARBEARIA}* 💈\nPara começarmos, qual é o seu *nome*?"), None
        return tela_escolher_servico(sender, nome_salvo), None

    # 3. Captura do nome do cliente
    if session["step"] == "pedindo_nome":
        nome_limpo = re.sub(r"[^a-zA-ZÀ-ÿ\s]", "", texto_original).strip()
        if len(nome_limpo) < 2:
            return build_text(sender, "Por favor, digite seu nome para o agendamento:"), None
        salvar_nome_cliente(sender, nome_limpo)
        return tela_escolher_servico(sender, nome_limpo.title()), None

    # 4. Escolha do serviço
    if session["step"] == "escolhendo_servico" and user_input in SERVICOS:
        return tela_escolher_data(sender, user_input), None

    # 5. Escolha da data
    if session["step"] == "escolhendo_data":
        srv_id = session.get("servico_id", "srv_corte")
        data_escolhida, erro_data = interpretar_data(user_input)
        if erro_data:
            return build_text(sender, erro_data), None
        if not data_escolhida:
            return build_text(
                sender,
                "Não reconheci essa data. Escolha um dos botões acima ou digite no formato *DD/MM* (ex: *15/12*) ou *amanhã*.",
            ), None
        return tela_escolher_horario(sender, srv_id, data_escolhida), None

    # 6. Escolha do horário e fechamento
    if session["step"] == "escolhendo_horario":
        srv_id = session.get("servico_id", "srv_corte")
        data_str = session.get("data", hoje_br().isoformat())
        srv = SERVICOS[srv_id]
        livres = horarios_livres_para_servico(srv["duracao"], data_str)

        candidato = normalizar_horario(user_input)

        if candidato and candidato in livres:
            nome_cliente = nome_salvo or "Cliente"
            ag = registrar_agendamento(sender, nome_cliente, srv, data_str, candidato)
            user_sessions[chave_sessao] = {"step": "inicio"}

            status_agenda = (
                "✅ *Sincronizado automaticamente no Google Calendar!*"
                if ag.get("sincronizado_google")
                else f"📲 *Salvar na agenda do celular:*\n{ag['link_google_agenda']}"
            )

            msg_cliente = build_text(
                sender,
                f"✅ *Agendamento confirmado na {NOME_BARBEARIA}, {nome_cliente}!*\n\n"
                f"• *Serviço:* {ag['servico']} (R$ {ag['preco']},00)\n"
                f"• *Data:* {ag['data_formatada']}\n"
                f"• *Horário:* {ag['inicio']} às {ag['fim']} ({ag['duracao']} min)\n\n"
                f"_(Se precisar desmarcar, envie *cancelar*)_",
            )

            msg_barbeiro = build_text(
                TELEFONE_BARBEIRO,
                f"📅 *Novo agendamento na {NOME_BARBEARIA}!*\n\n"
                f"• *Cliente:* {ag['cliente_nome']} (+{ag['cliente']})\n"
                f"• *Serviço:* {ag['servico']} (R$ {ag['preco']},00)\n"
                f"• *Data:* {ag['data_formatada']}\n"
                f"• *Horário:* {ag['inicio']} às {ag['fim']} ({ag['duracao']} min)\n\n"
                f"{status_agenda}",
            )
            return msg_cliente, msg_barbeiro

        if not livres:
            return tela_escolher_data(sender, srv_id), None

        return build_text(
            sender,
            f"Horário indisponível ou inválido. Horários livres em *{formatar_data_br(data_str)}*: {', '.join(livres)}.",
        ), None

    # Fallback inicial
    if not nome_salvo:
        user_sessions[chave_sessao] = {"step": "pedindo_nome"}
        return build_text(sender, f"Olá! Bem-vindo à *{NOME_BARBEARIA}* 💈\nQual é o seu *nome*?"), None
    return tela_escolher_servico(sender, nome_salvo), None


# ================= ROTAS WEBHOOK META =================
@app.get("/webhook")
async def verify_webhook(request: Request):
    params = request.query_params
    if params.get("hub.mode") == "subscribe" and params.get("hub.verify_token") == VERIFY_TOKEN:
        return Response(content=params.get("hub.challenge"), media_type="text/plain")
    raise HTTPException(status_code=403, detail="Token inválido")


@app.post("/webhook")
async def receive_message(request: Request):
    try:
        data = await request.json()
    except Exception as e:
        print("JSON inválido no webhook:", e)
        return {"status": "ignored"}

    try:
        entries = data.get("entry") or []
        if not entries:
            return {"status": "ignored"}
        changes = entries[0].get("changes") or []
        if not changes:
            return {"status": "ignored"}
        entry = changes[0].get("value") or {}

        statuses = entry.get("statuses") or []
        if statuses:
            print("Status de entrega WhatsApp:", json.dumps(statuses[0], ensure_ascii=False))
            return {"status": "status_logged"}

        messages = entry.get("messages") or []
        if not messages:
            return {"status": "ignored"}

        msg = messages[0]
        sender = msg.get("from")
        msg_type = msg.get("type")
        if not sender or not msg_type:
            return {"status": "ignored"}

        user_input = ""
        if msg_type == "text":
            user_input = ((msg.get("text") or {}).get("body") or "").strip()
        elif msg_type == "interactive":
            interactive = msg.get("interactive") or {}
            itype = interactive.get("type")
            if itype == "button_reply":
                user_input = ((interactive.get("button_reply") or {}).get("id") or "").strip()
            elif itype == "list_reply":
                user_input = ((interactive.get("list_reply") or {}).get("id") or "").strip()

        if not user_input:
            return {"status": "ignored"}

        msg_cliente, msg_barbeiro = processar_mensagem(sender, user_input)
        await send_whatsapp_message(msg_cliente)
        if msg_barbeiro:
            await send_whatsapp_message(msg_barbeiro)
    except Exception as e:
        print("Erro ao processar webhook:", e)

    return {"status": "ok"}


# ================= ROTAS AGENDA E SIMULADOR =================
@app.get("/agenda/evento/{evento_id}.ics")
async def baixar_ics(evento_id: str):
    ag = next((a for a in ler_json(ARQUIVO_AGENDA, []) if a.get("id") == evento_id), None)
    if not ag:
        raise HTTPException(status_code=404, detail="Agendamento não encontrado")

    dt_ini = ag["data"].replace("-", "") + "T" + ag["inicio"].replace(":", "") + "00"
    dt_fim = ag["data"].replace("-", "") + "T" + ag["fim"].replace(":", "") + "00"
    conteudo_ics = (
        "BEGIN:VCALENDAR\r\n"
        "VERSION:2.0\r\n"
        f"PRODID:-//{NOME_BARBEARIA}//Agenda//PT-BR\r\n"
        "BEGIN:VEVENT\r\n"
        f"UID:{ag['id']}@guedesbarber\r\n"
        f"DTSTAMP:{datetime.now(ZoneInfo('UTC')).strftime('%Y%m%dT%H%M%SZ')}\r\n"
        f"DTSTART:{dt_ini}\r\n"
        f"DTEND:{dt_fim}\r\n"
        f"SUMMARY:💈 {ag['servico']} - {ag['cliente_nome']} ({NOME_BARBEARIA})\r\n"
        f"DESCRIPTION:Cliente: {ag['cliente_nome']} (+{ag['cliente']}) | Valor: R$ {ag['preco']},00\r\n"
        "END:VEVENT\r\n"
        "END:VCALENDAR\r\n"
    )
    return Response(
        content=conteudo_ics,
        media_type="text/calendar",
        headers={"Content-Disposition": f"attachment; filename=agendamento_{evento_id}.ics"},
    )


@app.get("/agenda", response_class=HTMLResponse)
async def ver_agenda_barbeiro():
    agendamentos = sorted(ler_json(ARQUIVO_AGENDA, []), key=lambda x: (x["data"], x["inicio"]))
    itens_html = ""
    for ag in agendamentos:
        badge_sync = (
            '<span style="color:#137333;font-weight:bold;">✅ Sincronizado no Google Calendar</span>'
            if ag.get("sincronizado_google")
            else ""
        )
        itens_html += f"""
        <div style="border:1px solid #ddd; border-radius:8px; padding:12px; margin-bottom:10px; background:#fff;">
            <strong>📅 {ag.get('data_formatada', ag['data'])} • ⏰ {ag['inicio']} às {ag['fim']}</strong> ({ag['duracao']} min)<br>
            <b>{ag['servico']}</b> (R$ {ag['preco']},00) — Cliente: <b>{ag.get('cliente_nome', 'Cliente')}</b> (+{ag['cliente']})<br>
            {badge_sync}<br>
            <a href="{ag['link_google_agenda']}" target="_blank" style="background:#1a73e8; color:#fff; padding:6px 10px; border-radius:5px; text-decoration:none; font-size:13px;">📅 Abrir no Google Agenda</a>
            <a href="/agenda/evento/{ag['id']}.ics" style="background:#075e54; color:#fff; padding:6px 10px; border-radius:5px; text-decoration:none; font-size:13px; margin-left:6px;">📲 Baixar .ics</a>
        </div>
        """
    if not itens_html:
        itens_html = "<p>Nenhum horário marcado ainda.</p>"

    return f"""
    <!DOCTYPE html>
    <html lang="pt-BR">
    <head><meta charset="UTF-8"><title>Agenda - {NOME_BARBEARIA}</title></head>
    <body style="font-family:Arial,sans-serif; background:#f4f4f4; padding:20px; max-width:600px; margin:auto;">
        <h2>💈 Agenda — {NOME_BARBEARIA}</h2>
        <p><a href="/chat">← Voltar para o Simulador de Atendimento</a></p>
        {itens_html}
    </body>
    </html>
    """


class SimularEntrada(BaseModel):
    telefone: str = "5584992359188"
    mensagem: str


@app.post("/simular")
async def simular_conversa(dados: SimularEntrada):
    msg_cliente, msg_barbeiro = processar_mensagem(dados.telefone, dados.mensagem)
    return {
        "de": dados.telefone,
        "entrada": dados.mensagem,
        "resposta_bot": msg_cliente,
        "notificacao_barbeiro": msg_barbeiro,
    }


@app.get("/chat", response_class=HTMLResponse)
async def chat_visual():
    return f"""
    <!DOCTYPE html>
    <html lang="pt-BR">
    <head>
        <meta charset="UTF-8">
        <title>Simulador - {NOME_BARBEARIA}</title>
        <style>
            body {{ font-family: Arial, sans-serif; background: #ece5dd; display: flex; justify-content: center; padding: 20px; }}
            .box {{ width: 450px; background: #fff; border-radius: 10px; overflow: hidden; box-shadow: 0 2px 10px rgba(0,0,0,.15); }}
            .top {{ background: #075e54; color: #fff; padding: 14px; font-weight: bold; display: flex; justify-content: space-between; align-items: center; }}
            .top a {{ color: #dcf8c6; font-size: 12px; text-decoration: none; }}
            .bar-cliente {{ background: #f0f2f5; padding: 8px 12px; font-size: 12px; border-bottom: 1px solid #ddd; display: flex; gap: 6px; align-items: center; }}
            .bar-cliente input {{ flex: 1; padding: 4px 8px; border: 1px solid #ccc; border-radius: 4px; font-size: 12px; }}
            #msgs {{ height: 420px; overflow-y: auto; padding: 14px; display: flex; flex-direction: column; gap: 8px; background: #efeae2; }}
            .user {{ align-self: flex-end; background: #dcf8c6; padding: 8px 12px; border-radius: 8px; max-width: 80%; }}
            .bot {{ align-self: flex-start; background: #fff; padding: 8px 12px; border-radius: 8px; max-width: 85%; white-space: pre-wrap; box-shadow: 0 1px 2px rgba(0,0,0,.1); }}
            .barber-alert {{ align-self: center; background: #fff3cd; border: 1px solid #ffeeba; color: #856404; padding: 8px 12px; border-radius: 8px; font-size: 12px; width: 92%; white-space: pre-wrap; }}
            .btns {{ display: flex; flex-wrap: wrap; gap: 6px; margin-top: 8px; }}
            .btn-opt {{ background: #fff; border: 1px solid #128c7e; color: #128c7e; padding: 5px 10px; border-radius: 15px; cursor: pointer; font-size: 13px; }}
            .btn-opt:hover {{ background: #128c7e; color: #fff; }}
            .form {{ display: flex; border-top: 1px solid #ddd; }}
            input.msg-in {{ flex: 1; border: none; padding: 12px; outline: none; }}
            button.send {{ background: #128c7e; color: #fff; border: none; padding: 0 18px; cursor: pointer; font-weight: bold; }}
        </style>
    </head>
    <body>
        <div class="box">
            <div class="top">
                <span>💈 {NOME_BARBEARIA}</span>
                <a href="/agenda" target="_blank">📅 Ver Agenda do Barbeiro</a>
            </div>
            <div class="bar-cliente">
                <span>Cliente (tel):</span>
                <input id="tel" value="5584992359188" />
            </div>
            <div id="msgs"></div>
            <div class="form">
                <input id="txt" class="msg-in" placeholder="Digite 'oi' para começar..." onkeydown="if(event.key==='Enter') enviar()" />
                <button class="send" onclick="enviar()">Enviar</button>
            </div>
        </div>
        <script>
            async function enviar(textoForcado, labelExibicao) {{
                const input = document.getElementById('txt');
                const tel = document.getElementById('tel').value.trim() || "5584992359188";
                const texto = textoForcado || input.value.trim();
                if (!texto) return;
                addMsg(labelExibicao || texto, 'user');
                input.value = '';

                const res = await fetch('/simular', {{
                    method: 'POST',
                    headers: {{ 'Content-Type': 'application/json' }},
                    body: JSON.stringify({{ telefone: tel, mensagem: texto }})
                }});
                const data = await res.json();
                renderBot(data.resposta_bot);
                if (data.notificacao_barbeiro) {{
                    renderBarbeiro(data.notificacao_barbeiro);
                }}
            }}

            function addMsg(texto, cls) {{
                const div = document.createElement('div');
                div.className = cls;
                div.textContent = texto;
                const box = document.getElementById('msgs');
                box.appendChild(div);
                box.scrollTop = box.scrollHeight;
            }}

            function renderBarbeiro(resp) {{
                const texto = resp?.text?.body || "";
                const div = document.createElement('div');
                div.className = 'barber-alert';
                div.innerHTML = "<b>📲 Enviado ao celular do barbeiro:</b><br>" + texto.replace(/(https?:\\/\\/[^\\s]+)/g, '<a href="$1" target="_blank">Abrir na Agenda do Celular</a>');
                const box = document.getElementById('msgs');
                box.appendChild(div);
                box.scrollTop = box.scrollHeight;
            }}

            function renderBot(resp) {{
                if (typeof resp === 'string') {{ addMsg(resp, 'bot'); return; }}
                const texto = resp?.interactive?.body?.text || resp?.text?.body || JSON.stringify(resp, null, 2);
                const div = document.createElement('div');
                div.className = 'bot';
                div.textContent = texto;

                const botoes = resp?.interactive?.action?.buttons || [];
                const secoes = resp?.interactive?.action?.sections || [];
                const linhasLista = secoes.flatMap(s => s.rows || []);

                if (botoes.length || linhasLista.length) {{
                    const wrap = document.createElement('div');
                    wrap.className = 'btns';
                    botoes.forEach(b => {{
                        const btn = document.createElement('button');
                        btn.className = 'btn-opt';
                        btn.textContent = b.reply.title;
                        btn.onclick = () => enviar(b.reply.id, b.reply.title);
                        wrap.appendChild(btn);
                    }});
                    linhasLista.forEach(r => {{
                        const btn = document.createElement('button');
                        btn.className = 'btn-opt';
                        btn.textContent = r.title;
                        btn.title = r.description || "";
                        btn.onclick = () => enviar(r.id, r.title);
                        wrap.appendChild(btn);
                    }});
                    div.appendChild(wrap);
                }}
                const box = document.getElementById('msgs');
                box.appendChild(div);
                box.scrollTop = box.scrollHeight;
            }}
        </script>
    </body>
    </html>
    """