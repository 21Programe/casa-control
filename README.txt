CASA CONTROL FULLSTACK - CARDÁPIO IA CORRIGIDO

CORREÇÃO DESTA VERSÃO:

- Corrigido o JavaScript da tela Cardápio IA.
- Agora o botão "Ver receitas de hoje" chama corretamente:
  GET /api/recipes/today
- Se o Ollama estiver rodando, usa gemma2:2b.
- Se o Ollama falhar, usa receitas locais automáticas.
- O cardápio é salvo por data no SQLite.

COMO ATUALIZAR:

1. Pare o servidor antigo com CTRL + C.
2. Extraia esta pasta no Desktop.
3. Copie seu banco antigo, se quiser manter dados:

Copy-Item "C:\Users\diego\OneDrive\Desktop\gestao_casa_app_cardapio_ia\gestao_casa.db" "C:\Users\diego\OneDrive\Desktop\gestao_casa_app_cardapio_ia_corrigido\gestao_casa.db" -Force

4. Rode:

cd C:\Users\diego\OneDrive\Desktop\gestao_casa_app_cardapio_ia_corrigido\backend
python -m uvicorn main:app --reload --host 127.0.0.1 --port 8000

5. Abra:

http://127.0.0.1:8000

TESTE:

- Vá em Compras e confira itens no Estoque Atual.
- Vá em Cardápio IA.
- Clique em Ver receitas de hoje.
- O terminal deve mostrar:
  GET /api/recipes/today 200 OK