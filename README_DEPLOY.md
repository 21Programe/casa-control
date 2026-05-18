# Casa Control — Deploy

Este pacote está pronto para hospedagem.

## Rodar local

```powershell
cd backend
python -m uvicorn main:app --reload --host 127.0.0.1 --port 8000
```

## Deploy simples em Railway

1. Suba esta pasta para um repositório GitHub.
2. No Railway, crie um novo projeto.
3. Escolha "Deploy from GitHub repo".
4. Selecione o repositório.
5. Configure as variáveis:
   - `DATA_DIR=/data`
   - `DATABASE_PATH=/data/gestao_casa.db`
6. Configure volume/persistent storage montado em `/data`.
7. Start command:
   ```bash
   python -m uvicorn backend.main:app --host 0.0.0.0 --port $PORT
   ```

## Deploy simples em Render

1. Suba esta pasta para um repositório GitHub.
2. No Render, crie um Web Service.
3. Selecione o repositório.
4. Build command:
   ```bash
   pip install -r backend/requirements.txt
   ```
5. Start command:
   ```bash
   python -m uvicorn backend.main:app --host 0.0.0.0 --port $PORT
   ```
6. Configure Disk:
   - Mount path: `/data`
   - Size: 1 GB
7. Configure variáveis:
   - `DATA_DIR=/data`
   - `DATABASE_PATH=/data/gestao_casa.db`

## Importante sobre o Cérebro/Ollama

O Ollama local do seu PC não roda automaticamente dentro dessas hospedagens.
Na nuvem, o app continua funcionando com modo local por regras.

Para usar Ollama em produção, use uma VPS e instale o Ollama no próprio servidor, ou configure:
`OLLAMA_BASE_URL=https://seu-servidor-ollama`
