import csv
import io
import json
import math
import os
import re
import secrets
import sqlite3
from datetime import date, datetime, timedelta
from functools import wraps
from pathlib import Path
from urllib.parse import urljoin

from flask import (
    Flask, Response, flash, g, jsonify, redirect, render_template,
    request, send_file, session, url_for
)
from werkzeug.security import check_password_hash, generate_password_hash

try:
    import segno
except Exception:  # pragma: no cover
    segno = None

BASE_DIR = Path(__file__).resolve().parent
INSTANCE_DIR = BASE_DIR / "instance"
INSTANCE_DIR.mkdir(exist_ok=True)
DB_PATH = INSTANCE_DIR / "proati.db"

# Localmente o sistema usa SQLite automaticamente.
# No Render, basta criar a variável de ambiente DATABASE_URL com a URL do PostgreSQL.
DATABASE_URL = os.environ.get("DATABASE_URL", "").strip()
USE_POSTGRES = DATABASE_URL.startswith(("postgresql://", "postgres://"))

if USE_POSTGRES:
    import psycopg
else:
    psycopg = None

app = Flask(__name__)
app.secret_key = os.environ.get("SECRET_KEY", "proati-local-dev-2026")
app.config["DATABASE"] = DATABASE_URL if USE_POSTGRES else str(DB_PATH)

DB_INITIALIZED = False

class DualRow(dict):
    """Linha compatível com sqlite3.Row: permite row['campo'] e row[0]."""
    def __init__(self, columns, values):
        super().__init__(zip(columns, values))
        self._values = tuple(values)
    def __getitem__(self, key):
        if isinstance(key, int):
            return self._values[key]
        return super().__getitem__(key)


def dual_row_factory(cursor):
    columns = [col.name for col in cursor.description]
    def make_row(values):
        return DualRow(columns, values)
    return make_row


def sql_for_engine(sql):
    """Converte SQL simples do SQLite para PostgreSQL quando necessário."""
    if not USE_POSTGRES:
        return sql
    out = sql
    if re.match(r"^\s*INSERT\s+OR\s+IGNORE\s+INTO", out, flags=re.I):
        out = re.sub(r"INSERT\s+OR\s+IGNORE\s+INTO", "INSERT INTO", out, flags=re.I)
        if "ON CONFLICT" not in out.upper():
            out = out.rstrip().rstrip(";") + " ON CONFLICT DO NOTHING"
    out = out.replace("?", "%s")
    return out

STATUS_OPTIONS = [
    ("presente", "Presente"),
    ("falta_justificada", "Falta justificada / abono / atestado"),
    ("falta_sem_justificativa", "Falta sem justificativa"),
    ("recesso", "Recesso remunerado"),
    ("jornada_reduzida", "Jornada reduzida"),
    ("sem_expediente", "Sem expediente / feriado / ponto facultativo"),
    ("pendente", "Pendente"),
]

DEFAULT_CHECKLIST_ITEMS = [
    ("Organização dos notebooks nos carrinhos", "Organizar os notebooks nos seus devidos carrinhos, conferindo quantidade, carregadores e identificação."),
    ("Verificação de notebooks com avarias severas", "Verificar notes com tela quebrada, teclado danificado, carcaça quebrada, bateria ruim ou defeitos graves."),
    ("Abertura de chamado Positivo com NIT", "Quando houver avaria severa, registrar chamado na Positivo para manutenção, informando NIT, patrimônio e descrição do problema."),
    ("Formatação padrão PRODESP", "Formatar computadores no padrão PRODESP somente quando realmente necessário e autorizado."),
    ("Uso de pendrive de formatação", "Utilizar pendrive de formatação apenas em casos necessários, registrando o equipamento e o motivo."),
    ("Orientação aos professores", "Auxiliar professores no uso de senhas, acesso de alunos, equipamentos e recursos digitais."),
    ("Auxílio nas plataformas digitais", "Apoiar o uso de plataformas educacionais, sistemas digitais e ferramentas institucionais."),
    ("Apoio na aplicação de provas", "Organizar equipamentos, acessos e suporte durante avaliações e provas digitais."),
    ("Apoio aos gestores", "Prestar apoio à gestão escolar em demandas de tecnologia, relatórios, acessos e organização de recursos."),
    ("Avaliação de equipamentos de rede", "Verificar funcionamento de roteadores, switches, pontos de rede e conectividade."),
    ("Verificação de cabeamentos", "Avaliar cabeamentos, conexões soltas, pontos sem sinal e necessidade de manutenção."),
    ("Registro de demandas de TI", "Registrar ocorrências, demandas técnicas e encaminhamentos realizados."),
    ("Alinhamento com supervisor", "Realizar alinhamentos periódicos com o supervisor sobre atividades, pendências e prioridades."),
]

DEFAULT_SEMESTRAL_TEXT = """Organização dos notebooks nos seus devidos carrinhos, conferindo quantidade, carregadores e condições de uso.
Verificação de notebooks com avarias severas, como tela quebrada, teclado danificado, carcaça quebrada, bateria com defeito ou falhas graves de funcionamento.
Abertura de chamado junto à Positivo, com registro de NIT, para equipamentos com avarias que necessitam de manutenção técnica.
Formatação de computadores no padrão PRODESP quando realmente necessário, com registro do equipamento e justificativa.
Uso de pendrive de formatação somente em casos necessários e autorizados.
Orientação aos professores no acesso a plataformas, recuperação ou apoio com senhas de alunos e uso de equipamentos.
Organização dos equipamentos para uso pedagógico, aulas, avaliações e atividades digitais.
Auxílio nas plataformas digitais educacionais e administrativas.
Apoio na aplicação de provas digitais, organização de computadores e suporte aos alunos e professores.
Apoio aos gestores em demandas relacionadas à tecnologia, equipamentos, sistemas e organização dos recursos.
Avaliação de equipamentos de rede, conectividade, roteadores, switches e pontos de acesso.
Verificação de cabeamentos, pontos de rede, conexões soltas e falhas de infraestrutura.
Registro de ocorrências, demandas técnicas, necessidades de manutenção e encaminhamentos realizados.
Alinhamentos periódicos com o supervisor para definição de prioridades, acompanhamento das atividades e feedback."""


def get_db():
    if "db" not in g:
        if USE_POSTGRES:
            g.db = psycopg.connect(app.config["DATABASE"], row_factory=dual_row_factory)
        else:
            g.db = sqlite3.connect(app.config["DATABASE"])
            g.db.row_factory = sqlite3.Row
    return g.db


@app.teardown_appcontext
def close_db(error=None):
    db = g.pop("db", None)
    if db is not None:
        db.close()


def db_execute(sql, params=(), commit=False):
    sql = sql_for_engine(sql)
    cur = get_db().execute(sql, params or ())
    if commit:
        get_db().commit()
    return cur


def db_executemany(sql, seq_of_params, commit=False):
    sql = sql_for_engine(sql)
    cur = get_db().cursor()
    cur.executemany(sql, seq_of_params)
    if commit:
        get_db().commit()
    return cur


def execute_schema(schema_sql):
    db = get_db()
    if USE_POSTGRES:
        pg_schema = schema_sql.replace("INTEGER PRIMARY KEY AUTOINCREMENT", "SERIAL PRIMARY KEY")
        pg_schema = pg_schema.replace("criado_em TEXT DEFAULT CURRENT_TIMESTAMP", "criado_em TIMESTAMP DEFAULT CURRENT_TIMESTAMP")
        pg_schema = pg_schema.replace("atualizado_em TEXT DEFAULT CURRENT_TIMESTAMP", "atualizado_em TIMESTAMP DEFAULT CURRENT_TIMESTAMP")
        pg_schema = pg_schema.replace("usado_em TEXT", "usado_em TIMESTAMP")
        pg_schema = pg_schema.replace("data_conferencia TEXT DEFAULT CURRENT_DATE", "data_conferencia DATE DEFAULT CURRENT_DATE")
        for statement in pg_schema.split(";"):
            statement = statement.strip()
            if statement:
                db.execute(statement)
    else:
        db.executescript(schema_sql)
    db.commit()


def init_db():
    db = get_db()
    schema = r"""
    CREATE TABLE IF NOT EXISTS usuarios (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        nome TEXT NOT NULL,
        email TEXT UNIQUE NOT NULL,
        senha_hash TEXT NOT NULL,
        perfil TEXT NOT NULL DEFAULT 'gestao',
        ativo INTEGER NOT NULL DEFAULT 1
    );

    CREATE TABLE IF NOT EXISTS estagiarios (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        nome TEXT NOT NULL,
        rg TEXT,
        cpf TEXT,
        ra TEXT,
        escola TEXT DEFAULT 'E.E. Monsenhor Bicudo',
        supervisor TEXT,
        digitador TEXT,
        suplente TEXT,
        curso TEXT,
        instituicao_ensino TEXT,
        banco TEXT,
        agencia TEXT,
        conta TEXT,
        data_inicio TEXT,
        data_fim TEXT,
        jornada_horas REAL DEFAULT 6,
        horario_entrada TEXT DEFAULT '08:00',
        horario_saida TEXT DEFAULT '14:00',
        bolsa_mensal REAL DEFAULT 1500,
        transporte_dia REAL DEFAULT 19.85,
        beneficio_dia REAL DEFAULT 12.00,
        status TEXT DEFAULT 'ativo',
        observacoes TEXT,
        criado_em TEXT DEFAULT CURRENT_TIMESTAMP
    );

    CREATE TABLE IF NOT EXISTS documentos (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        estagiario_id INTEGER UNIQUE NOT NULL,
        tce_assinado INTEGER DEFAULT 0,
        documento_pessoal INTEGER DEFAULT 0,
        comprovante_matricula INTEGER DEFAULT 0,
        dados_bancarios INTEGER DEFAULT 0,
        plano_atividades INTEGER DEFAULT 0,
        folha_fisica_assinada INTEGER DEFAULT 0,
        relatorio_6_meses INTEGER DEFAULT 0,
        termo_realizacao INTEGER DEFAULT 0,
        observacoes TEXT,
        atualizado_em TEXT DEFAULT CURRENT_TIMESTAMP,
        FOREIGN KEY(estagiario_id) REFERENCES estagiarios(id) ON DELETE CASCADE
    );

    CREATE TABLE IF NOT EXISTS competencias (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        ano INTEGER NOT NULL,
        mes INTEGER NOT NULL,
        dias_uteis INTEGER NOT NULL,
        extras_json TEXT DEFAULT '[]',
        modo TEXT DEFAULT 'automatico',
        observacoes TEXT,
        UNIQUE(ano, mes)
    );

    CREATE TABLE IF NOT EXISTS frequencias (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        estagiario_id INTEGER NOT NULL,
        data TEXT NOT NULL,
        competencia TEXT NOT NULL,
        status TEXT NOT NULL DEFAULT 'presente',
        entrada TEXT,
        saida TEXT,
        observacao TEXT,
        atualizado_em TEXT DEFAULT CURRENT_TIMESTAMP,
        UNIQUE(estagiario_id, data),
        FOREIGN KEY(estagiario_id) REFERENCES estagiarios(id) ON DELETE CASCADE
    );

    CREATE TABLE IF NOT EXISTS checklist_itens (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        titulo TEXT NOT NULL,
        descricao TEXT,
        ativo INTEGER DEFAULT 1,
        padrao INTEGER DEFAULT 0
    );

    CREATE TABLE IF NOT EXISTS checklist_registros (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        estagiario_id INTEGER NOT NULL,
        competencia TEXT NOT NULL,
        item_id INTEGER NOT NULL,
        feito INTEGER DEFAULT 0,
        observacao TEXT,
        data_conferencia TEXT DEFAULT CURRENT_DATE,
        UNIQUE(estagiario_id, competencia, item_id),
        FOREIGN KEY(estagiario_id) REFERENCES estagiarios(id) ON DELETE CASCADE,
        FOREIGN KEY(item_id) REFERENCES checklist_itens(id) ON DELETE CASCADE
    );

    CREATE TABLE IF NOT EXISTS relatorios_semestrais (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        estagiario_id INTEGER NOT NULL,
        periodo_inicio TEXT NOT NULL,
        periodo_fim TEXT NOT NULL,
        atividades TEXT,
        chamados_positivo TEXT,
        formatacoes TEXT,
        orientacoes_professores TEXT,
        plataformas_provas TEXT,
        apoio_gestao TEXT,
        rede_cabeamento TEXT,
        alinhamentos_supervisor TEXT,
        avaliacao_supervisor TEXT,
        pendencias TEXT,
        criado_em TEXT DEFAULT CURRENT_TIMESTAMP,
        FOREIGN KEY(estagiario_id) REFERENCES estagiarios(id) ON DELETE CASCADE
    );

    CREATE TABLE IF NOT EXISTS folhas_qr (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        token TEXT UNIQUE NOT NULL,
        estagiario_id INTEGER NOT NULL,
        competencia TEXT NOT NULL,
        criado_em TEXT DEFAULT CURRENT_TIMESTAMP,
        usado_em TEXT,
        FOREIGN KEY(estagiario_id) REFERENCES estagiarios(id) ON DELETE CASCADE
    );
    """
    execute_schema(schema)
    seed_initial_data()


def seed_initial_data():
    total_users = db_execute("SELECT COUNT(*) AS total FROM usuarios").fetchone()[0]
    if total_users == 0:
        db_execute(
            "INSERT INTO usuarios (nome, email, senha_hash, perfil) VALUES (?, ?, ?, ?)",
            ("Administrador", "admin@escola.com", generate_password_hash("123456"), "gestao"),
            commit=True,
        )
    total_items = db_execute("SELECT COUNT(*) AS total FROM checklist_itens").fetchone()[0]
    if total_items == 0:
        db_executemany(
            "INSERT INTO checklist_itens (titulo, descricao, ativo, padrao) VALUES (?, ?, 1, 1)",
            DEFAULT_CHECKLIST_ITEMS,
            commit=True,
        )


@app.before_request
def ensure_database():
    global DB_INITIALIZED
    if USE_POSTGRES:
        if not DB_INITIALIZED:
            init_db()
            DB_INITIALIZED = True
    elif not DB_PATH.exists():
        init_db()


def login_required(view):
    @wraps(view)
    def wrapped(*args, **kwargs):
        if "usuario_id" not in session:
            return redirect(url_for("login", next=request.path))
        return view(*args, **kwargs)
    return wrapped


def current_user():
    if "usuario_id" not in session:
        return None
    return db_execute("SELECT * FROM usuarios WHERE id=?", (session["usuario_id"],)).fetchone()


@app.context_processor
def inject_globals():
    return {
        "usuario_logado": current_user(),
        "now": datetime.now(),
        "status_options": STATUS_OPTIONS,
        "format_currency": format_currency,
        "month_name": month_name,
    }


def parse_float(value, default=0.0):
    if value is None:
        return default
    if isinstance(value, (int, float)):
        return float(value)
    s = str(value).strip().replace("R$", "").replace(".", "").replace(",", ".")
    if not s:
        return default
    try:
        return float(s)
    except ValueError:
        return default


def format_currency(value):
    try:
        value = float(value or 0)
    except Exception:
        value = 0
    s = f"{value:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")
    return f"R$ {s}"


def month_name(m):
    nomes = ["", "janeiro", "fevereiro", "março", "abril", "maio", "junho", "julho", "agosto", "setembro", "outubro", "novembro", "dezembro"]
    try:
        return nomes[int(m)]
    except Exception:
        return ""


def competence_str(year, month):
    return f"{int(year):04d}-{int(month):02d}"


def first_last_day(year, month):
    start = date(year, month, 1)
    if month == 12:
        end = date(year + 1, 1, 1) - timedelta(days=1)
    else:
        end = date(year, month + 1, 1) - timedelta(days=1)
    return start, end


def easter_date(year):
    # Meeus/Jones/Butcher Gregorian algorithm
    a = year % 19
    b = year // 100
    c = year % 100
    d = b // 4
    e = b % 4
    f = (b + 8) // 25
    g = (b - f + 1) // 3
    h = (19 * a + b - d - g + 15) % 30
    i = c // 4
    k = c % 4
    l = (32 + 2 * e + 2 * i - h - k) % 7
    m = (a + 11 * h + 22 * l) // 451
    month = (h + l - 7 * m + 114) // 31
    day = ((h + l - 7 * m + 114) % 31) + 1
    return date(year, month, day)


def brazil_holidays(year):
    e = easter_date(year)
    fixed = {
        date(year, 1, 1): "Confraternização Universal",
        date(year, 4, 21): "Tiradentes",
        date(year, 5, 1): "Dia do Trabalho",
        date(year, 9, 7): "Independência do Brasil",
        date(year, 10, 12): "Nossa Senhora Aparecida",
        date(year, 11, 2): "Finados",
        date(year, 11, 15): "Proclamação da República",
        date(year, 11, 20): "Consciência Negra",
        date(year, 12, 25): "Natal",
    }
    movable = {
        e - timedelta(days=48): "Carnaval - segunda",
        e - timedelta(days=47): "Carnaval - terça",
        e - timedelta(days=2): "Sexta-feira Santa",
        e + timedelta(days=60): "Corpus Christi",
    }
    fixed.update(movable)
    return fixed


def parse_extra_dates(text):
    extras = []
    if not text:
        return extras
    for line in str(text).splitlines():
        raw = line.strip()
        if not raw:
            continue
        if ";" in raw:
            dt_part, label = raw.split(";", 1)
            label = label.strip()
        else:
            dt_part, label = raw, "Feriado/ponto facultativo"
        dt_part = dt_part.strip()
        parsed = None
        for fmt in ("%Y-%m-%d", "%d/%m/%Y", "%d-%m-%Y"):
            try:
                parsed = datetime.strptime(dt_part, fmt).date()
                break
            except ValueError:
                pass
        if parsed:
            extras.append({"data": parsed.isoformat(), "descricao": label})
    return extras


def business_days(year, month, extras=None):
    extras = extras or []
    holiday_map = brazil_holidays(year)
    for ex in extras:
        try:
            holiday_map[datetime.strptime(ex["data"], "%Y-%m-%d").date()] = ex.get("descricao", "Extra")
        except Exception:
            continue
    start, end = first_last_day(year, month)
    days = []
    current = start
    while current <= end:
        if current.weekday() < 5 and current not in holiday_map:
            days.append(current)
        current += timedelta(days=1)
    return days, holiday_map


def ensure_competence(year, month):
    year, month = int(year), int(month)
    comp = db_execute("SELECT * FROM competencias WHERE ano=? AND mes=?", (year, month)).fetchone()
    if comp:
        try:
            extras = json.loads(comp["extras_json"] or "[]")
        except Exception:
            extras = []
        return comp, extras
    days, _ = business_days(year, month, [])
    db_execute(
        "INSERT INTO competencias (ano, mes, dias_uteis, extras_json, modo) VALUES (?, ?, ?, ?, ?)",
        (year, month, len(days), "[]", "automatico"),
        commit=True,
    )
    return db_execute("SELECT * FROM competencias WHERE ano=? AND mes=?", (year, month)).fetchone(), []


def get_intern(intern_id):
    return db_execute("SELECT * FROM estagiarios WHERE id=?", (intern_id,)).fetchone()


def active_interns():
    return db_execute("SELECT * FROM estagiarios WHERE status!='encerrado' ORDER BY nome").fetchall()


def parse_date_safe(value):
    """Aceita aaaa-mm-dd e dd/mm/aaaa. Retorna None se a data estiver vazia/inválida."""
    if not value:
        return None
    value = str(value).strip()
    for fmt in ("%Y-%m-%d", "%d/%m/%Y", "%d-%m-%Y"):
        try:
            return datetime.strptime(value, fmt).date()
        except Exception:
            pass
    return None


def active_business_days_for_intern(est, year, month, extras, fallback_to_month=False):
    days, _ = business_days(year, month, extras)
    if not est:
        return days if fallback_to_month else []
    start_contract = parse_date_safe(est["data_inicio"])
    end_contract = parse_date_safe(est["data_fim"])
    result = []
    for d in days:
        if start_contract and d < start_contract:
            continue
        if end_contract and d > end_contract:
            continue
        result.append(d)
    if fallback_to_month and not result:
        return days
    return result

def upsert_frequency(estagiario_id, dt, status, entrada=None, saida=None, observacao=None):
    comp = dt.strftime("%Y-%m") if isinstance(dt, date) else str(dt)[:7]
    data_iso = dt.isoformat() if isinstance(dt, date) else str(dt)
    db_execute(
        """
        INSERT INTO frequencias (estagiario_id, data, competencia, status, entrada, saida, observacao, atualizado_em)
        VALUES (?, ?, ?, ?, ?, ?, ?, CURRENT_TIMESTAMP)
        ON CONFLICT(estagiario_id, data)
        DO UPDATE SET status=excluded.status, entrada=excluded.entrada, saida=excluded.saida,
                      observacao=excluded.observacao, atualizado_em=CURRENT_TIMESTAMP
        """,
        (estagiario_id, data_iso, comp, status, entrada, saida, observacao),
        commit=True,
    )


def generate_presence_for_intern(estagiario_id, year, month, overwrite=False):
    est = get_intern(estagiario_id)
    comp, extras = ensure_competence(year, month)
    days = active_business_days_for_intern(est, int(year), int(month), extras, fallback_to_month=True)
    created = 0
    for d in days:
        exists = db_execute("SELECT id, status FROM frequencias WHERE estagiario_id=? AND data=?", (estagiario_id, d.isoformat())).fetchone()
        # Se já existe falta/recesso lançado, não mexe. Se está pendente, transforma em presença.
        if exists and not overwrite and exists["status"] != "pendente":
            continue
        upsert_frequency(estagiario_id, d, "presente", est["horario_entrada"], est["horario_saida"], "Gerado automaticamente como presença")
        created += 1
    return created


def generate_by_totals(estagiario_id, year, month, totals):
    est = get_intern(estagiario_id)
    comp, extras = ensure_competence(year, month)
    days = active_business_days_for_intern(est, int(year), int(month), extras, fallback_to_month=True)
    status_sequence = []
    for status in ["presente", "falta_justificada", "falta_sem_justificativa", "recesso", "jornada_reduzida", "sem_expediente"]:
        status_sequence.extend([status] * max(0, int(totals.get(status, 0) or 0)))
    # fill remaining with presente to avoid missing rows
    if len(status_sequence) < len(days):
        status_sequence.extend(["presente"] * (len(days) - len(status_sequence)))
    status_sequence = status_sequence[:len(days)]
    for d, status in zip(days, status_sequence):
        upsert_frequency(estagiario_id, d, status, est["horario_entrada"] if status in ("presente", "jornada_reduzida") else "", est["horario_saida"] if status in ("presente", "jornada_reduzida") else "", "Gerado por totais")
    return len(days)


def frequencies_for_month(estagiario_id, year, month):
    comp = competence_str(year, month)
    rows = db_execute(
        "SELECT * FROM frequencias WHERE estagiario_id=? AND competencia=? ORDER BY data",
        (estagiario_id, comp),
    ).fetchall()
    return {r["data"]: r for r in rows}


def calculate_payment(est, year, month):
    comp, extras = ensure_competence(year, month)
    dias_uteis_mes = int(comp["dias_uteis"])
    active_days = active_business_days_for_intern(est, int(year), int(month), extras, fallback_to_month=True)
    active_count = len(active_days)
    freq_map = frequencies_for_month(est["id"], year, month)
    counts = {k: 0 for k, _ in STATUS_OPTIONS}
    counts["pendente"] = 0
    for d in active_days:
        row = freq_map.get(d.isoformat())
        status = row["status"] if row else "pendente"
        if status not in counts:
            counts[status] = 0
        counts[status] += 1
    bolsa_mensal = float(est["bolsa_mensal"] or 0)
    transporte_dia = float(est["transporte_dia"] or 0)
    beneficio_dia = float(est["beneficio_dia"] or 0)
    base_days = max(dias_uteis_mes, 1)
    bolsa_dia = bolsa_mensal / base_days
    # Bolsa is paid for active contract business days except unjustified absence and pending days.
    dias_bolsa = counts.get("presente", 0) + counts.get("falta_justificada", 0) + counts.get("recesso", 0) + counts.get("jornada_reduzida", 0) + counts.get("sem_expediente", 0)
    dias_aux = counts.get("presente", 0) + counts.get("jornada_reduzida", 0)
    bolsa = round(bolsa_dia * dias_bolsa, 2)
    # if full month and no FS/pending and no inactive, preserve exact monthly amount
    if active_count == dias_uteis_mes and counts.get("falta_sem_justificativa", 0) == 0 and counts.get("pendente", 0) == 0:
        bolsa = bolsa_mensal
    transporte = round(transporte_dia * dias_aux, 2)
    beneficio = round(beneficio_dia * dias_aux, 2)
    total = round(bolsa + transporte + beneficio, 2)
    descontos = {
        "bolsa_falta_sem_justificativa": round(bolsa_dia * counts.get("falta_sem_justificativa", 0), 2),
        "auxilios_nao_pagos_fj_recesso_sem_expediente": round((transporte_dia + beneficio_dia) * (counts.get("falta_justificada", 0) + counts.get("recesso", 0) + counts.get("sem_expediente", 0)), 2),
    }
    return {
        "estagiario": est,
        "competencia": competence_str(year, month),
        "dias_uteis_mes": dias_uteis_mes,
        "dias_ativos_contrato": active_count,
        "counts": counts,
        "bolsa_dia": bolsa_dia,
        "dias_bolsa": dias_bolsa,
        "dias_aux": dias_aux,
        "bolsa": bolsa,
        "transporte": transporte,
        "beneficio": beneficio,
        "total": total,
        "descontos": descontos,
        "pendente": counts.get("pendente", 0) > 0,
    }


def calculate_recesso(est):
    today = date.today()
    try:
        start = datetime.strptime(est["data_inicio"], "%Y-%m-%d").date() if est["data_inicio"] else today
    except Exception:
        start = today
    try:
        end_contract = datetime.strptime(est["data_fim"], "%Y-%m-%d").date() if est["data_fim"] else today
    except Exception:
        end_contract = today
    end_calc = min(today, end_contract) if end_contract >= start else today
    days_stage = max(0, (end_calc - start).days + 1)
    acquired = math.ceil((days_stage / 30.0) * 2.5) if days_stage else 0
    # limit 30 per completed/partial 12-month period for simplicity
    max_allowed = max(30, math.ceil(days_stage / 365.0) * 30) if days_stage else 0
    acquired = min(acquired, max_allowed)
    used = db_execute("SELECT COUNT(*) FROM frequencias WHERE estagiario_id=? AND status='recesso'", (est["id"],)).fetchone()[0]
    return {"dias_estagiados": days_stage, "adquirido": acquired, "usado": used, "saldo": max(0, acquired - used)}


def create_or_get_qr_token(estagiario_id, competencia):
    row = db_execute("SELECT * FROM folhas_qr WHERE estagiario_id=? AND competencia=? ORDER BY id DESC LIMIT 1", (estagiario_id, competencia)).fetchone()
    if row:
        return row["token"]
    token = secrets.token_urlsafe(16)
    db_execute("INSERT INTO folhas_qr (token, estagiario_id, competencia) VALUES (?, ?, ?)", (token, estagiario_id, competencia), commit=True)
    return token


def qr_svg_for_url(url):
    if segno is None:
        return "<div class='qr-fallback'>Instale segno para gerar QR</div>"
    qr = segno.make(url, error="m")
    out = io.BytesIO()
    qr.save(out, kind="svg", scale=5, xmldecl=False, svgns=True)
    return out.getvalue().decode("utf-8")


@app.route("/login", methods=["GET", "POST"])
def login():
    init_db()
    if request.method == "POST":
        email = request.form.get("email", "").strip().lower()
        senha = request.form.get("senha", "")
        user = db_execute("SELECT * FROM usuarios WHERE email=? AND ativo=1", (email,)).fetchone()
        if user and check_password_hash(user["senha_hash"], senha):
            session["usuario_id"] = user["id"]
            session["usuario_nome"] = user["nome"]
            return redirect(request.args.get("next") or url_for("dashboard"))
        flash("Login ou senha inválidos.", "danger")
    return render_template("login.html")


@app.route("/logout")
def logout():
    session.clear()
    return redirect(url_for("login"))


@app.route("/")
@login_required
def dashboard():
    estagiarios = db_execute("SELECT * FROM estagiarios ORDER BY nome").fetchall()
    total = len(estagiarios)
    ativos = len([e for e in estagiarios if e["status"] == "ativo"])
    docs_pendentes = 0
    for e in estagiarios:
        doc = db_execute("SELECT * FROM documentos WHERE estagiario_id=?", (e["id"],)).fetchone()
        if not doc or sum(int(doc[k] or 0) for k in ["tce_assinado", "documento_pessoal", "comprovante_matricula", "dados_bancarios", "plano_atividades"]) < 5:
            docs_pendentes += 1
    today = date.today()
    proximos_fim = []
    for e in estagiarios:
        if e["data_fim"]:
            try:
                fim = datetime.strptime(e["data_fim"], "%Y-%m-%d").date()
                if 0 <= (fim - today).days <= 90:
                    proximos_fim.append(e)
            except Exception:
                pass
    return render_template("dashboard.html", total=total, ativos=ativos, docs_pendentes=docs_pendentes, proximos_fim=proximos_fim, estagiarios=estagiarios)


@app.route("/estagiarios")
@login_required
def estagiarios():
    q = request.args.get("q", "").strip()
    if q:
        rows = db_execute("SELECT * FROM estagiarios WHERE nome LIKE ? OR cpf LIKE ? OR rg LIKE ? ORDER BY nome", (f"%{q}%", f"%{q}%", f"%{q}%")).fetchall()
    else:
        rows = db_execute("SELECT * FROM estagiarios ORDER BY nome").fetchall()
    return render_template("estagiarios.html", estagiarios=rows, q=q)


@app.route("/estagiarios/novo", methods=["GET", "POST"])
@login_required
def estagiario_novo():
    if request.method == "POST":
        return save_estagiario()
    return render_template("estagiario_form.html", estagiario=None)


@app.route("/estagiarios/<int:estagiario_id>/editar", methods=["GET", "POST"])
@login_required
def estagiario_editar(estagiario_id):
    est = get_intern(estagiario_id)
    if not est:
        flash("Estagiário não encontrado.", "warning")
        return redirect(url_for("estagiarios"))
    if request.method == "POST":
        return save_estagiario(estagiario_id)
    return render_template("estagiario_form.html", estagiario=est)


def save_estagiario(estagiario_id=None):
    fields = [
        "nome", "rg", "cpf", "ra", "escola", "supervisor", "digitador", "suplente", "curso", "instituicao_ensino",
        "banco", "agencia", "conta", "data_inicio", "data_fim", "horario_entrada", "horario_saida", "status", "observacoes",
    ]
    data = {f: request.form.get(f, "").strip() for f in fields}
    data["jornada_horas"] = parse_float(request.form.get("jornada_horas"), 6)
    data["bolsa_mensal"] = parse_float(request.form.get("bolsa_mensal"), 1500)
    data["transporte_dia"] = parse_float(request.form.get("transporte_dia"), 19.85)
    data["beneficio_dia"] = parse_float(request.form.get("beneficio_dia"), 12)
    if not data["nome"]:
        flash("Informe o nome do estagiário.", "danger")
        return redirect(request.referrer or url_for("estagiarios"))
    if estagiario_id:
        sql = """
            UPDATE estagiarios SET nome=?, rg=?, cpf=?, ra=?, escola=?, supervisor=?, digitador=?, suplente=?, curso=?, instituicao_ensino=?,
            banco=?, agencia=?, conta=?, data_inicio=?, data_fim=?, jornada_horas=?, horario_entrada=?, horario_saida=?, bolsa_mensal=?, transporte_dia=?, beneficio_dia=?, status=?, observacoes=?
            WHERE id=?
        """
        params = [data[k] for k in fields[:15]] + [data["jornada_horas"], data["horario_entrada"], data["horario_saida"], data["bolsa_mensal"], data["transporte_dia"], data["beneficio_dia"], data["status"], data["observacoes"], estagiario_id]
        db_execute(sql, params, commit=True)
        flash("Estagiário atualizado com sucesso.", "success")
    else:
        sql = """
            INSERT INTO estagiarios (nome, rg, cpf, ra, escola, supervisor, digitador, suplente, curso, instituicao_ensino,
            banco, agencia, conta, data_inicio, data_fim, jornada_horas, horario_entrada, horario_saida, bolsa_mensal, transporte_dia, beneficio_dia, status, observacoes)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """
        params = [data[k] for k in fields[:15]] + [data["jornada_horas"], data["horario_entrada"], data["horario_saida"], data["bolsa_mensal"], data["transporte_dia"], data["beneficio_dia"], data["status"], data["observacoes"]]
        if USE_POSTGRES:
            cur = db_execute(sql + " RETURNING id", params)
            estagiario_id = cur.fetchone()["id"]
            get_db().commit()
        else:
            cur = db_execute(sql, params, commit=True)
            estagiario_id = cur.lastrowid
        db_execute("INSERT OR IGNORE INTO documentos (estagiario_id) VALUES (?)", (estagiario_id,), commit=True)
        flash("Estagiário cadastrado com sucesso.", "success")
    return redirect(url_for("estagiarios"))


@app.route("/documentos", methods=["GET", "POST"])
@login_required
def documentos():
    if request.method == "POST":
        est_id = int(request.form.get("estagiario_id"))
        fields = ["tce_assinado", "documento_pessoal", "comprovante_matricula", "dados_bancarios", "plano_atividades", "folha_fisica_assinada", "relatorio_6_meses", "termo_realizacao"]
        values = {f: 1 if request.form.get(f) == "on" else 0 for f in fields}
        obs = request.form.get("observacoes", "")
        db_execute(
            f"""
            INSERT INTO documentos (estagiario_id, {', '.join(fields)}, observacoes, atualizado_em)
            VALUES ({', '.join(['?'] * (len(fields)+2))}, CURRENT_TIMESTAMP)
            ON CONFLICT(estagiario_id) DO UPDATE SET
            {', '.join([f'{field}=excluded.{field}' for field in fields])}, observacoes=excluded.observacoes, atualizado_em=CURRENT_TIMESTAMP
            """,
            [est_id] + [values[f] for f in fields] + [obs],
            commit=True,
        )
        flash("Documentos atualizados.", "success")
        return redirect(url_for("documentos", estagiario_id=est_id))
    estagiarios_rows = db_execute("SELECT * FROM estagiarios ORDER BY nome").fetchall()
    selected_id = request.args.get("estagiario_id", type=int)
    selected = get_intern(selected_id) if selected_id else (estagiarios_rows[0] if estagiarios_rows else None)
    doc = None
    if selected:
        db_execute("INSERT OR IGNORE INTO documentos (estagiario_id) VALUES (?)", (selected["id"],), commit=True)
        doc = db_execute("SELECT * FROM documentos WHERE estagiario_id=?", (selected["id"],)).fetchone()
    resumo = []
    for e in estagiarios_rows:
        d = db_execute("SELECT * FROM documentos WHERE estagiario_id=?", (e["id"],)).fetchone()
        obrig = ["tce_assinado", "documento_pessoal", "comprovante_matricula", "dados_bancarios", "plano_atividades"]
        ok = d and all(int(d[k] or 0) == 1 for k in obrig)
        resumo.append({"estagiario": e, "ok": ok})
    return render_template("documentos.html", estagiarios=estagiarios_rows, selected=selected, doc=doc, resumo=resumo)


@app.route("/competencias", methods=["GET", "POST"])
@login_required
def competencias():
    if request.method == "POST":
        year = int(request.form.get("ano"))
        month = int(request.form.get("mes"))
        modo = request.form.get("modo", "automatico")
        extras = parse_extra_dates(request.form.get("extras"))
        dias_calc, holiday_map = business_days(year, month, extras)
        dias_uteis = int(request.form.get("dias_uteis_manual") or len(dias_calc)) if modo == "manual" else len(dias_calc)
        obs = request.form.get("observacoes", "")
        db_execute(
            """
            INSERT INTO competencias (ano, mes, dias_uteis, extras_json, modo, observacoes)
            VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT(ano, mes) DO UPDATE SET dias_uteis=excluded.dias_uteis, extras_json=excluded.extras_json, modo=excluded.modo, observacoes=excluded.observacoes
            """,
            (year, month, dias_uteis, json.dumps(extras, ensure_ascii=False), modo, obs),
            commit=True,
        )
        flash(f"Competência {competence_str(year, month)} salva com {dias_uteis} dias úteis.", "success")
        return redirect(url_for("competencias", ano=year, mes=month))
    today = date.today()
    year = request.args.get("ano", today.year, type=int)
    month = request.args.get("mes", today.month, type=int)
    comp, extras = ensure_competence(year, month)
    days, holidays = business_days(year, month, extras)
    extras_text = "\n".join([f"{x['data']}; {x.get('descricao','Extra')}" for x in extras])
    rows = db_execute("SELECT * FROM competencias ORDER BY ano DESC, mes DESC LIMIT 24").fetchall()
    return render_template("competencias.html", comp=comp, rows=rows, year=year, month=month, days=days, holidays=holidays, extras_text=extras_text)


@app.route("/frequencia", methods=["GET", "POST"])
@login_required
def frequencia():
    estagiarios_rows = active_interns()
    today = date.today()
    selected_id = request.values.get("estagiario_id", type=int) or (estagiarios_rows[0]["id"] if estagiarios_rows else None)
    year = request.values.get("ano", today.year, type=int)
    month = request.values.get("mes", today.month, type=int)
    if request.method == "POST" and selected_id:
        action = request.form.get("action")
        if action == "auto":
            overwrite = request.form.get("overwrite") == "on"
            count = generate_presence_for_intern(selected_id, year, month, overwrite=overwrite)
            flash(f"Presenças automáticas geradas: {count} dias.", "success")
        elif action == "totais":
            totals = {
                "presente": request.form.get("total_presente", 0),
                "falta_justificada": request.form.get("total_fj", 0),
                "falta_sem_justificativa": request.form.get("total_fs", 0),
                "recesso": request.form.get("total_recesso", 0),
                "jornada_reduzida": request.form.get("total_jr", 0),
                "sem_expediente": request.form.get("total_se", 0),
            }
            count = generate_by_totals(selected_id, year, month, totals)
            flash(f"Frequência gerada por totais em {count} dias úteis.", "success")
        elif action == "lote":
            status = request.form.get("status_lote", "presente")
            di = datetime.strptime(request.form.get("data_inicio_lote"), "%Y-%m-%d").date()
            df = datetime.strptime(request.form.get("data_fim_lote"), "%Y-%m-%d").date()
            obs = request.form.get("observacao_lote", "")
            comp, extras = ensure_competence(year, month)
            allowed = {d.isoformat() for d in active_business_days_for_intern(get_intern(selected_id), year, month, extras, fallback_to_month=True)}
            cur = di
            saved = 0
            while cur <= df:
                if cur.isoformat() in allowed:
                    upsert_frequency(selected_id, cur, status, "", "", obs)
                    saved += 1
                cur += timedelta(days=1)
            flash(f"Lançamento em lote salvo em {saved} dias.", "success")
        elif action == "manual":
            saved = 0
            for key, value in request.form.items():
                if key.startswith("status__"):
                    data_iso = key.split("__", 1)[1]
                    dt = datetime.strptime(data_iso, "%Y-%m-%d").date()
                    entrada = request.form.get(f"entrada__{data_iso}", "")
                    saida = request.form.get(f"saida__{data_iso}", "")
                    obs = request.form.get(f"obs__{data_iso}", "")
                    upsert_frequency(selected_id, dt, value, entrada, saida, obs)
                    saved += 1
            flash(f"Frequência manual salva: {saved} registros.", "success")
        return redirect(url_for("frequencia", estagiario_id=selected_id, ano=year, mes=month))
    selected = get_intern(selected_id) if selected_id else None
    comp, extras = ensure_competence(year, month)
    days = active_business_days_for_intern(selected, year, month, extras, fallback_to_month=True) if selected else []
    freq_map = frequencies_for_month(selected_id, year, month) if selected_id else {}
    registros = []
    for d in days:
        registros.append({"data": d, "freq": freq_map.get(d.isoformat())})
    resumo = calculate_payment(selected, year, month) if selected else None
    return render_template("frequencia.html", estagiarios=estagiarios_rows, selected=selected, year=year, month=month, comp=comp, registros=registros, resumo=resumo)


@app.route("/folha-pagamento", methods=["GET", "POST"])
@login_required
def folha_pagamento():
    today = date.today()
    year = request.values.get("ano", today.year, type=int)
    month = request.values.get("mes", today.month, type=int)
    if request.method == "POST":
        action = request.form.get("action")
        if action == "gerar_todos":
            total = 0
            for e in active_interns():
                total += generate_presence_for_intern(e["id"], year, month, overwrite=False)
            flash(f"Presenças geradas para todos: {total} registros novos.", "success")
        return redirect(url_for("folha_pagamento", ano=year, mes=month))
    comp, extras = ensure_competence(year, month)
    est_rows = active_interns()
    calculos = [calculate_payment(e, year, month) for e in est_rows]
    total_geral = sum(c["total"] for c in calculos)
    return render_template("folha_pagamento.html", year=year, month=month, comp=comp, calculos=calculos, total_geral=total_geral)


@app.route("/folha-pagamento/csv")
@login_required
def folha_pagamento_csv():
    today = date.today()
    year = request.args.get("ano", today.year, type=int)
    month = request.args.get("mes", today.month, type=int)
    output = io.StringIO()
    writer = csv.writer(output, delimiter=";")
    writer.writerow(["Competência", "Estagiário", "Dias úteis", "Presenças", "FJ", "FS", "Recesso", "JR", "Pendentes", "Bolsa", "Transporte", "Benefício", "Total"])
    for e in active_interns():
        c = calculate_payment(e, year, month)
        counts = c["counts"]
        writer.writerow([c["competencia"], e["nome"], c["dias_uteis_mes"], counts.get("presente", 0), counts.get("falta_justificada", 0), counts.get("falta_sem_justificativa", 0), counts.get("recesso", 0), counts.get("jornada_reduzida", 0), counts.get("pendente", 0), f"{c['bolsa']:.2f}", f"{c['transporte']:.2f}", f"{c['beneficio']:.2f}", f"{c['total']:.2f}"])
    return Response(output.getvalue().encode("utf-8-sig"), mimetype="text/csv", headers={"Content-Disposition": f"attachment; filename=previa_pagamento_{year}_{month:02d}.csv"})


@app.route("/imprimir/folha-pagamento")
@login_required
def imprimir_folha_pagamento():
    today = date.today()
    year = request.args.get("ano", today.year, type=int)
    month = request.args.get("mes", today.month, type=int)
    calculos = [calculate_payment(e, year, month) for e in active_interns()]
    return render_template("print_pagamento.html", year=year, month=month, calculos=calculos)


@app.route("/folha-qr")
@login_required
def folha_qr():
    estagiarios_rows = active_interns()
    today = date.today()
    est_id = request.args.get("estagiario_id", type=int) or (estagiarios_rows[0]["id"] if estagiarios_rows else None)
    year = request.args.get("ano", today.year, type=int)
    month = request.args.get("mes", today.month, type=int)
    selected = get_intern(est_id) if est_id else None
    comp, extras = ensure_competence(year, month)
    qr_svg = None
    token = None
    days = []
    if selected:
        token = create_or_get_qr_token(selected["id"], competence_str(year, month))
        mobile_url = url_for("mobile_folha", token=token, _external=True)
        qr_svg = qr_svg_for_url(mobile_url)
        days = active_business_days_for_intern(selected, year, month, extras, fallback_to_month=True)
    return render_template("print_folha.html", estagiarios=estagiarios_rows, selected=selected, year=year, month=month, comp=comp, days=days, qr_svg=qr_svg, token=token, printable=False)


@app.route("/scanner")
@login_required
def qr_scanner():
    return render_template("qr_scanner.html")


@app.route("/mobile/folha/<token>", methods=["GET", "POST"])
def mobile_folha(token):
    row = db_execute("SELECT * FROM folhas_qr WHERE token=?", (token,)).fetchone()
    if not row:
        return "Folha não encontrada ou QR inválido.", 404
    est = get_intern(row["estagiario_id"])
    year, month = map(int, row["competencia"].split("-"))
    comp, extras = ensure_competence(year, month)
    days = active_business_days_for_intern(est, year, month, extras, fallback_to_month=True)
    if request.method == "POST":
        saved = 0
        for d in days:
            iso = d.isoformat()
            status = request.form.get(f"status__{iso}", "presente")
            entrada = request.form.get(f"entrada__{iso}", est["horario_entrada"])
            saida = request.form.get(f"saida__{iso}", est["horario_saida"])
            obs = request.form.get(f"obs__{iso}", "Registrado pelo QR no celular")
            upsert_frequency(est["id"], d, status, entrada, saida, obs)
            saved += 1
        db_execute("UPDATE folhas_qr SET usado_em=CURRENT_TIMESTAMP WHERE token=?", (token,), commit=True)
        return render_template("mobile_salvo.html", est=est, competencia=row["competencia"], saved=saved)
    freq_map = frequencies_for_month(est["id"], year, month)
    registros = [{"data": d, "freq": freq_map.get(d.isoformat())} for d in days]
    return render_template("mobile_folha.html", est=est, competencia=row["competencia"], registros=registros, token=token)


@app.route("/recesso")
@login_required
def recesso():
    est_rows = active_interns()
    dados = []
    for e in est_rows:
        dados.append({"estagiario": e, "recesso": calculate_recesso(e)})
    return render_template("recesso.html", dados=dados)


@app.route("/checklist", methods=["GET", "POST"])
@login_required
def checklist():
    today = date.today()
    est_rows = active_interns()
    selected_id = request.values.get("estagiario_id", type=int) or (est_rows[0]["id"] if est_rows else None)
    year = request.values.get("ano", today.year, type=int)
    month = request.values.get("mes", today.month, type=int)
    comp = competence_str(year, month)
    if request.method == "POST":
        action = request.form.get("action")
        if action == "add_item":
            titulo = request.form.get("titulo", "").strip()
            descricao = request.form.get("descricao", "").strip()
            if titulo:
                db_execute("INSERT INTO checklist_itens (titulo, descricao, ativo, padrao) VALUES (?, ?, 1, 0)", (titulo, descricao), commit=True)
                flash("Item de checklist adicionado.", "success")
        elif action == "save" and selected_id:
            items = db_execute("SELECT * FROM checklist_itens WHERE ativo=1 ORDER BY id").fetchall()
            for item in items:
                feito = 1 if request.form.get(f"feito__{item['id']}") == "on" else 0
                obs = request.form.get(f"obs__{item['id']}", "")
                db_execute(
                    """
                    INSERT INTO checklist_registros (estagiario_id, competencia, item_id, feito, observacao, data_conferencia)
                    VALUES (?, ?, ?, ?, ?, CURRENT_DATE)
                    ON CONFLICT(estagiario_id, competencia, item_id) DO UPDATE SET feito=excluded.feito, observacao=excluded.observacao, data_conferencia=CURRENT_DATE
                    """,
                    (selected_id, comp, item["id"], feito, obs),
                    commit=True,
                )
            flash("Checklist salvo.", "success")
        return redirect(url_for("checklist", estagiario_id=selected_id, ano=year, mes=month))
    selected = get_intern(selected_id) if selected_id else None
    items = db_execute("SELECT * FROM checklist_itens WHERE ativo=1 ORDER BY id").fetchall()
    records = {}
    if selected:
        for r in db_execute("SELECT * FROM checklist_registros WHERE estagiario_id=? AND competencia=?", (selected["id"], comp)).fetchall():
            records[r["item_id"]] = r
    return render_template("checklist.html", estagiarios=est_rows, selected=selected, year=year, month=month, comp=comp, items=items, records=records)


@app.route("/relatorios-semestrais")
@login_required
def relatorios_semestrais():
    rows = db_execute(
        """
        SELECT r.*, e.nome AS estagiario_nome FROM relatorios_semestrais r
        JOIN estagiarios e ON e.id=r.estagiario_id
        ORDER BY r.criado_em DESC
        """
    ).fetchall()
    return render_template("relatorios_semestrais.html", rows=rows)


@app.route("/relatorios-semestrais/novo", methods=["GET", "POST"])
@login_required
def relatorio_semestral_novo():
    est_rows = active_interns()
    if request.method == "POST":
        fields = ["estagiario_id", "periodo_inicio", "periodo_fim", "atividades", "chamados_positivo", "formatacoes", "orientacoes_professores", "plataformas_provas", "apoio_gestao", "rede_cabeamento", "alinhamentos_supervisor", "avaliacao_supervisor", "pendencias"]
        values = [request.form.get(f, "").strip() for f in fields]
        if not values[0]:
            flash("Selecione o estagiário.", "danger")
            return redirect(url_for("relatorio_semestral_novo"))
        db_execute(
            """
            INSERT INTO relatorios_semestrais (estagiario_id, periodo_inicio, periodo_fim, atividades, chamados_positivo, formatacoes, orientacoes_professores, plataformas_provas, apoio_gestao, rede_cabeamento, alinhamentos_supervisor, avaliacao_supervisor, pendencias)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            values,
            commit=True,
        )
        flash("Relatório semestral salvo.", "success")
        return redirect(url_for("relatorios_semestrais"))
    return render_template("relatorio_semestral_form.html", estagiarios=est_rows, default_text=DEFAULT_SEMESTRAL_TEXT)


@app.route("/relatorios-semestrais/<int:relatorio_id>/imprimir")
@login_required
def relatorio_semestral_imprimir(relatorio_id):
    r = db_execute(
        """
        SELECT r.*, e.nome AS estagiario_nome, e.rg, e.cpf, e.escola, e.supervisor, e.curso, e.instituicao_ensino
        FROM relatorios_semestrais r JOIN estagiarios e ON e.id=r.estagiario_id
        WHERE r.id=?
        """,
        (relatorio_id,),
    ).fetchone()
    if not r:
        flash("Relatório não encontrado.", "warning")
        return redirect(url_for("relatorios_semestrais"))
    return render_template("print_relatorio_semestral.html", r=r)


@app.route("/api/calcular-dias")
@login_required
def api_calcular_dias():
    year = request.args.get("ano", type=int)
    month = request.args.get("mes", type=int)
    extras = parse_extra_dates(request.args.get("extras", ""))
    days, holidays = business_days(year, month, extras)
    return jsonify({"dias_uteis": len(days), "dias": [d.isoformat() for d in days]})


@app.cli.command("init-db")
def init_db_command():
    init_db()
    print("Banco inicializado.")


@app.route("/healthz")
def healthz():
    return "ok", 200


if __name__ == "__main__":
    with app.app_context():
        init_db()
    debug = os.environ.get("FLASK_DEBUG", "0") == "1"
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", 5000)), debug=debug)
