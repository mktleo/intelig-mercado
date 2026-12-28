# Inteligência de Mercado Feeltech — GitHub Pages automatizado

Radar empresarial estático da Feeltech para acompanhar oportunidades, concorrentes, clientes e setor, mercado e alertas ligados à mineração brasileira e a equipamentos para correias transportadoras.

A página mantém tema claro por padrão, botão sol/luna, logomarca oficial, **Resumo executivo** com títulos turquesa, busca, filtros e estados visto/salvo/acompanhando no navegador. Em HTTP/HTTPS, ela carrega `data/signals.json`; ao abrir `index.html` diretamente por `file://`, usa os 7 sinais verificados em 28/12/2026 embutidos como fallback.

## Estrutura

```text
.
├── index.html
├── config/
│   └── sources.json
├── data/
│   └── signals.json
├── scripts/
│   └── update_signals.py
└── .github/
    └── workflows/
        └── update-and-deploy.yml
```

- `index.html` — interface, filtros, tema, estados locais e fallback dos dados iniciais.
- `data/signals.json` — sinais exibidos no GitHub Pages e resumo executivo.
- `config/sources.json` — feeds RSS/Atom, consultas, termos, regras de classificação e limites.
- `scripts/update_signals.py` — atualizador em Python usando somente a biblioteca padrão.
- `.github/workflows/update-and-deploy.yml` — atualização agendada, commit de dados e deploy no Pages.

## Como criar o repositório e publicar

1. No GitHub, crie um repositório **público**, por exemplo `intelig-mercado`.
2. Envie todo o conteúdo desta pasta para a raiz do repositório, incluindo as pastas ocultas `.github` e o arquivo `.gitignore`.
3. No repositório, abra **Settings → Pages**.
4. Em **Build and deployment → Source**, escolha **GitHub Actions**.
5. Abra **Actions → Atualizar sinais e publicar no GitHub Pages → Run workflow** para fazer a primeira publicação manual.
6. Depois que o workflow terminar, abra **Settings → Pages** para ver o endereço publicado. Ele normalmente fica parecido com:

   ```text
   https://SEU-USUARIO.github.io/intelig-mercado/
   ```

7. Confira o endereço no celular antes de enviar ao CEO.

Não é necessário criar branch `gh-pages`: o workflow gera e publica o artefato do Pages diretamente.

## Como a automação funciona

O workflow roda:

- manualmente, por **workflow_dispatch**; e
- automaticamente de segunda a sexta às **11:00 UTC**, equivalentes a **08:00 em America/Sao_Paulo (UTC-3)**.

Em cada execução, ele:

1. baixa o repositório;
2. configura Python 3.12;
3. executa `python scripts/update_signals.py --verbose`;
4. consulta os feeds públicos RSS/Atom configurados em `config/sources.json`;
5. deduplica por URL canônica e título normalizado;
6. classifica categoria, relevância, alerta, empresa, local e produtos por regras de termos;
7. preserva todos os sinais existentes, incluindo os 7 iniciais verificados manualmente;
8. adiciona no máximo `limits.maxNewPerRun` sinais novos — padrão: 8;
9. grava `data/signals.json` atomicamente somente se houver mudança;
10. faz commit apenas de `data/signals.json`, como `github-actions[bot]`, apenas se o arquivo mudou;
11. monta um artefato contendo somente `index.html`, `data/signals.json` e `.nojekyll` (as logos estão embutidas no HTML);
12. publica esse artefato no GitHub Pages.

O workflow não tem gatilho em `push`. Assim, o commit de dados feito pelo próprio bot não dispara uma nova execução e não cria loop.

## Fontes e regras atuais

As consultas iniciais cobrem:

- mineração, investimentos e expansões no Brasil;
- correias transportadoras, raspadores, alinhadores e roletes;
- Vale e projetos/expansões;
- Cedro Mineração e Mariana;
- Martin Engineering Brasil;
- Flexco e alinhamento de correias;
- licitações, pregões e PNCP;
- concorrentes e fabricantes, incluindo Tega.

Para ajustar a coleta, edite `config/sources.json`:

- `sources[].url` — URL RSS/Atom pública;
- `sources[].enabled` — liga ou desliga uma fonte;
- `sources[].terms` — termos que aumentam a pontuação daquela consulta;
- `sources[].confidence` — `baixa` ou `media` para itens automáticos;
- `limits.maxNewPerRun` — máximo de sinais novos por execução;
- `limits.maxTotalSignals` — teto total; a poda remove somente sinais automáticos antigos, nunca os manuais;
- `limits.lookbackDays` — idade máxima dos itens do feed;
- `limits.minScore` — pontuação mínima para aceitar um candidato;
- `limits.requestDelaySeconds` — pausa entre fontes para reduzir respostas de limite de taxa;
- `requiredAnyTerms`, `excludeTerms`, `negativeTerms` e `strongTerms` — filtro básico de pertinência, penalidade para ruído financeiro/operacional e exigência prática de termo ligado a transportadores, projeto, manutenção ou licitação;
- `categoryRules`, `relevanceRules`, `alertTerms`, `companyRules`, `locationRules` e `productRules` — classificação transparente por palavras e expressões.

Depois de editar fontes ou termos, rode primeiro em modo dry-run e revise os candidatos antes de deixar a automação publicar.

## Testes locais

Validar JSON e sintaxe:

```bash
python3 -m json.tool config/sources.json >/dev/null
python3 -m json.tool data/signals.json >/dev/null
python3 -m py_compile scripts/update_signals.py
```

Testar sem rede e sem gravar:

```bash
python3 scripts/update_signals.py --offline --verbose
```

Testar a coleta real sem gravar sinais novos:

```bash
python3 scripts/update_signals.py --dry-run --verbose
```

Executar a atualização de verdade:

```bash
python3 scripts/update_signals.py --verbose
```

Para testar a página como no GitHub Pages, sirva a pasta por HTTP:

```bash
python3 -m http.server 8000
```

Depois abra `http://localhost:8000/`. Abrir `index.html` por `file://` também funciona, mas usa somente o fallback embutido e não lê `data/signals.json`.

## Limitações importantes

### O GitHub Pages é público

Qualquer pessoa com o endereço consegue abrir a página. Em repositório público, código, fontes, regras e dados também ficam visíveis. **Não há senha real no GitHub Pages.** Não coloque aqui informações internas, preços, estratégias, dados de clientes ou qualquer conteúdo que a Feeltech não possa expor.

### Automação por RSS não é análise do Muse

Os sinais automáticos são coletados de títulos e resumos de feeds públicos e classificados por regras de termos. Isso é útil para triagem, mas **não equivale à verificação fonte a fonte nem à análise comercial feita no Muse**.

Cada item automático:

- recebe `origin: "automatico_rss"`;
- recebe `reviewRecommended: true`;
- tem confiança baixa ou média, nunca alta;
- usa `state: "Fato publicado"` apenas para o título/resumo publicado pela fonte;
- traz texto cauteloso de “por que interessa”, deixando claro que não confirma compra, contratação ou oportunidade;
- deve ser revisado na fonte original antes de qualquer decisão comercial.

O script não inventa valores, datas, empresas ou locais: quando o feed não informa, usa textos como “Empresa não identificada”, “Não informado” ou “Data não informada pela fonte”.

### Estados não sincronizam

Visto, salvo, acompanhando e preferência de tema ficam no `localStorage` de cada navegador/aparelho. O que o CEO marcar no celular não aparece no computador do Leo, e vice-versa.

### Feeds podem mudar ou falhar

Consultas RSS de terceiros podem mudar formato, atrasar, repetir notícias ou ficar indisponíveis. A falha de uma fonte é registrada no log, mas não interrompe as demais. Ainda assim, convém revisar periodicamente os sinais automáticos e remover manualmente itens fracos ou incorretos de `data/signals.json`.

## Revisão manual recomendada

Antes de apresentar uma atualização importante ao CEO:

1. abra os sinais novos marcados para revisão;
2. confira a fonte original, data, empresa e contexto;
3. corrija categoria, relevância, localização, produtos e texto de interesse quando necessário;
4. remova duplicatas semânticas que tenham URLs e títulos diferentes;
5. confirme que fato publicado, inferência e oportunidade potencial continuam separados;
6. só então envie o link atualizado.
