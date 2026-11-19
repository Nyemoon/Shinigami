# Shinigami de Memória

[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)

Monitor passivo de RAM e swap para Arch Linux com alertas remotos via Discord (embeds e gráficos de barras).

Diferente de utilitários como o **earlyoom** ou o **systemd-oomd** (que intervêm matando processos automaticamente), e de monitores de terminal interativos como o **btop** ou **htop** (que exigem terminal aberto o tempo todo), o **Shinigami apenas avisa**. Ele monitora silenciosamente em segundo plano e notifica seu Discord quando a máquina atinge níveis críticos, anexando um gráfico gerado sob demanda para você decidir o que fechar com calma antes do sistema travar.

<p align="center">
  <img src="assets/alerta_memoria.png" alt="Alerta de Pressão de Memória no Discord com Gráfico" width="500">
</p>

---

## Requisitos e Instalação

No Arch Linux, recomenda-se instalar diretamente via repositórios oficiais gerenciados pelo `pacman`:

```bash
sudo pacman -S python-psutil python-matplotlib
```

Caso utilize um ambiente virtual (`venv`):

```bash
python -m venv .venv
source .venv/bin/activate
pip install psutil matplotlib
```

| Pacote | Função | Obrigatório? |
|---|---|---|
| `psutil` | Coleta métricas de processos, memória e swap | Sim |
| `matplotlib` | Renderiza o gráfico de barras dos maiores consumidores | Recomendado (alerta exibe texto se ausente) |

> **Nota técnica:** A renderização do gráfico utiliza o próprio interpretador Python chamando o matplotlib via subprocesso em linha (`python -c ...`). Com isso, a biblioteca gráfica não fica carregada no processo principal, liberando 100% da sua memória de volta ao sistema operacional após cada alerta.

---

## Configuração

### Como criar o Webhook no Discord

1. No servidor do Discord, clique com botão direito no canal de texto desejado e selecione **Editar Canal** (ou no ícone de engrenagem).
2. Vá em **Integrações** > **Webhooks** > **Novo Webhook**.
3. Defina um nome e clique em **Copiar URL do Webhook**.

### Arquivo `.env` (recomendado)

Copie o arquivo de exemplo e defina a URL:

```bash
cp .env.example .env
chmod 600 .env
```

Edite o arquivo `.env`:

```ini
DISCORD_WEBHOOK_URL=https://discord.com/api/webhooks/SEU_ID/SEU_TOKEN
```

O script carrega o `.env` local automaticamente ao iniciar. Variáveis pré-definidas no ambiente do sistema têm precedência.

### Parâmetros internos (edite em `shinigami.py`)

| Constante | Padrão | Descrição |
|---|---|---|
| `INTERVALO` | `10` | Intervalo em segundos entre cada checagem |
| `LIMITE_RAM` | `85` | Porcentagem de RAM para acionar o alerta (>= 85%) |
| `LIMITE_SWAP` | `70` | Porcentagem de Swap para acionar o alerta (>= 70%) |
| `COOLDOWN` | `300` | Tempo mínimo em segundos entre alertas de pressão |

---

## Uso

### Execução direta no terminal

```bash
python shinigami.py
```

### Serviço do Systemd

O arquivo em `etc/systemd/system/shinigami.service` já vem configurado com diretivas de rede seguras (`After=network-online.target` e `Wants=network-online.target`).

#### Opção A: Serviço de Usuário (recomendado, sem sudo)

Esta opção não requer privilégios de root e executa com as permissões da sua própria conta de usuário:

```bash
# 1. Cria a pasta de unidades de usuário se não existir
mkdir -p ~/.config/systemd/user/

# 2. Copia o arquivo de serviço
cp etc/systemd/system/shinigami.service ~/.config/systemd/user/

# 3. No arquivo copiado em ~/.config/systemd/user/shinigami.service, remova a linha "User=..."

# 4. Habilita e inicia
systemctl --user daemon-reload
systemctl --user enable --now shinigami.service

# 5. Para verificar logs:
journalctl --user -u shinigami.service -f
```

#### Opção B: Serviço de Sistema (com sudo)

Se preferir rodar no escopo do sistema em `/etc/systemd/system/shinigami.service`, edite o arquivo para preencher `User` e os caminhos com o seu usuário:

```bash
# 1. Copia o modelo de serviço
sudo cp etc/systemd/system/shinigami.service /etc/systemd/system/shinigami.service

# 2. No arquivo /etc/systemd/system/shinigami.service, ajuste:
#    User=SEU_USUARIO
#    WorkingDirectory=/caminho/para/shinigami
#    EnvironmentFile=/caminho/para/shinigami/.env
#    ExecStart=/usr/bin/python3 /caminho/para/shinigami/shinigami.py

# 3. Recarrega o daemon e inicia
sudo systemctl daemon-reload
sudo systemctl enable --now shinigami.service
```

---

## Comportamento dos Alertas

| Evento | Formato no Discord |
|---|---|
| Shinigami iniciado | Embed verde informando início do monitoramento |
| Aplicativo vigiado aberto | Embed verde com status de RAM, Swap e consumo inicial em GiB |
| Aplicativo vigiado fechado | Embed cinza com status de RAM (com tolerância de 3 leituras) |
| Pressão de memória excedida | Embed vermelho com métricas e gráfico de barras com cores por processo |
| Shinigami encerrado | Embed amarelo disparado no encerramento limpo (SIGTERM/SIGINT) |

<p align="center">
  <img src="assets/app_aberto.png" alt="Alerta de Aplicativo Aberto com Consumo Inicial" width="420">
</p>

---

## Estrutura do Projeto

```
shinigami/
├── assets/
│   ├── alerta_memoria.png          # Captura do alerta de pressão de memória
│   └── app_aberto.png              # Captura do evento de aplicativo aberto
├── etc/
│   └── systemd/
│       └── system/
│           └── shinigami.service   # Modelo de serviço systemd
├── .env                            # Variáveis e webhook (permissão 600, ignorado no git)
├── .env.example                    # Modelo para configuração inicial
├── .gitignore                      # Padrões ignorados pelo git
├── LICENSE                         # Licença MIT
├── README.md                       # Documentação completa
└── shinigami.py                    # Script de monitoramento
```

---

## Licença

Este projeto é distribuído sob os termos da licença **MIT**. Consulte o arquivo [LICENSE](LICENSE) para obter o texto integral da licença.
