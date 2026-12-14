# Controle de remédios (Remedy Controller)

> **Sobre este projeto:** sou estudante de Defesa Cibernética na FIAP, não sou da área de desenvolvimento. Este projeto foi construído com auxílio de IA (vibe coding), revisado, corrigido e testado por mim, e roda em casa controlando os remédios da família. As decisões são minhas e eu sei explicar como cada parte funciona — o código nasceu de prompts, o entendimento não.

Aplicação **self-hosted** para controlar os medicamentos da família: estoque, horários das doses e avisos quando algo está acabando. Roda na sua própria máquina ou servidor — nenhum dado sai dela, exceto os avisos que você configurar (e-mail e/ou Telegram).

Feita em Python (Flask) + SQLite, com interface web simples. Sem conta, sem nuvem, sem mensalidade.

## O que ela faz

- **Cadastro de medicamentos** por pessoa, com busca no catálogo aberto da ANVISA (baixa a lista oficial de nomes e princípios ativos)
- **Posologia**: dose e horários de cada remédio, com duração do tratamento
- **Estoque automático**: cada dose no horário desconta do estoque — inclusive as doses perdidas se o computador ficou desligado, que são recuperadas ao ligar
- **Avisos de estoque baixo** por e-mail (com foto do remédio) e/ou Telegram, quando restam poucos dias
- **Lembretes na hora da dose** pelo Telegram, com botões para confirmar
- Suporta comprimidos e colírio (controle por duração do frasco)

## Como rodar

Pré-requisito: Python 3.10+.

1. Crie o ambiente e instale as dependências:

   ```bash
   python3 -m venv .venv
   source .venv/bin/activate
   pip install -r requirements.txt
   ```

2. Copie `.env.example` para `.env` e preencha o que for usar (e-mail e Telegram são opcionais — sem eles, o controle funciona, só não avisa):

   ```bash
   cp .env.example .env
   ```

   - E-mail: qualquer SMTP; no Gmail, use uma "senha de app"
   - Telegram: crie um bot com o [@BotFather](https://t.me/BotFather), pegue o token e o seu chat ID

3. Rode:

   ```bash
   python app.py
   ```

   E abra http://127.0.0.1:5000

4. Na aba **Cadastro**, ao buscar um remédio pela primeira vez, clique em "Baixar da Anvisa" para carregar a lista de nomes (ou salve o CSV de medicamentos de [dados.anvisa.gov.br](https://dados.anvisa.gov.br) em `dados/medicamentos.csv`).

## Fluxo de uso

**Cadastro** (remédio + mg + tratamento) → **Posologia** (dose e horários) → **Estoque** (quantos comprimidos tem). Depois disso, a aplicação cuida do resto: desconta as doses, calcula quantos dias o estoque dura e avisa antes de acabar.

## Dados e privacidade

Tudo fica local: banco SQLite (`remedios.db`), fotos em `static/fotos/` e o catálogo da ANVISA em `dados/`. Esses arquivos estão no `.gitignore` e nunca devem ser versionados. O `.env` guarda os segredos (senha de e-mail, token do Telegram) e também fica fora do Git.

## Licença

[MIT](LICENSE) — use, copie e modifique livremente.
