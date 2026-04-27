# Sistema PROATI Gestão Escolar - V10 Render/PostgreSQL

Sistema Flask para gestão interna PROATI: estagiários, documentos, frequência, folha/pagamento, recesso, folha com QR Code, checklist de TI e relatório semestral.

## Rodar local no Windows

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
pip install -r requirements.txt
python app.py
```

Acesse:

```text
http://127.0.0.1:5000
```

Login inicial:

```text
admin@escola.com
123456
```

## Banco de dados

- Localmente: usa SQLite automaticamente em `instance/proati.db`.
- No Render: usa PostgreSQL automaticamente quando existir a variável `DATABASE_URL`.

Não coloque senha do banco diretamente dentro do código. Cadastre no Render em **Environment Variables**.

## Deploy no Render

Crie um **Web Service** apontando para o repositório GitHub deste projeto.

Configuração:

```text
Language: Python 3
Build Command: pip install -r requirements.txt
Start Command: gunicorn app:app
Health Check Path: /healthz
```

Variáveis de ambiente no Render:

```text
DATABASE_URL = URL interna do PostgreSQL
SECRET_KEY = qualquer chave grande/segura
FLASK_DEBUG = 0
```

Depois do deploy, abra a URL gerada pelo Render e entre com o login inicial.

## Observação importante

Este sistema gera conferência interna para evitar erros. O lançamento oficial da folha continua sendo feito no portal CIEE/SEINTEC conforme orientação institucional.
