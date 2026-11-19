#!/usr/bin/env python3
"""Shinigami de memória com aviso no Discord.

- Avisa quando apps vigiados abrem/fecham, com a RAM naquele momento e quanto o app consome.
- Avisa quando RAM ou swap passam do limite, listando os maiores consumidores
  em um embed colorido com gráfico de barras anexado (renderizado em subprocesso).

A URL do webhook é lida de DISCORD_WEBHOOK_URL no ambiente ou no arquivo .env
localizado no mesmo diretório do script.
"""
import io
import json
import logging
import os
import signal
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
import uuid
from collections import defaultdict
from datetime import datetime, timezone

try:
    import psutil
except ImportError:
    raise SystemExit(
        "Dependência ausente: instale psutil com  pip install psutil  ou  sudo pacman -S python-psutil"
    )

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s  %(levelname)-8s  %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)
log = logging.getLogger(__name__)

# Configura diretório de cache do Matplotlib se não estiver definido
os.environ.setdefault("MPLCONFIGDIR", "/tmp/matplotlib-shinigami")


# ---------------------------------------------------------------------------
# Carregamento do .env
# ---------------------------------------------------------------------------

def _carregar_env(nome: str = ".env") -> None:
    """Carrega variáveis de um arquivo .env para os.environ (sem sobrescrever)."""
    caminho = os.path.join(os.path.dirname(os.path.abspath(__file__)), nome)
    if not os.path.isfile(caminho):
        return
    with open(caminho, encoding="utf-8") as f:
        for linha in f:
            linha = linha.strip()
            if not linha or linha.startswith("#") or "=" not in linha:
                continue
            chave, _, valor = linha.partition("=")
            chave = chave.strip()
            valor = valor.strip().strip('"').strip("'")
            os.environ.setdefault(chave, valor)
    log.debug("Variáveis carregadas de %s", caminho)


_carregar_env()

WEBHOOK_URL = os.environ.get("DISCORD_WEBHOOK_URL")

# ---------------------------------------------------------------------------
# Configuração
# ---------------------------------------------------------------------------

INTERVALO   = 10    # segundos entre leituras
LIMITE_RAM  = 85    # % de RAM para alertar
LIMITE_SWAP = 70    # % de swap para alertar
COOLDOWN    = 300   # segundos entre alertas de pressão (time.monotonic)

# Todos os aplicativos mapeados para monitoramento do sistema
APPS_VIGIADOS = {
    # --- Ferramentas de desenvolvimento ---
    "Antigravity IDE": ["antigravity-ide"],
    "Antigravity CLI": ["agy"],
    "VS Code":         ["code", "code-oss", "vscodium"],

    # --- Navegador ---
    "Chrome":          ["chrome"],

    # --- IA local ---
    "Ollama":          ["ollama"],

    # --- Servidores de aplicação ---
    "Uvicorn":         ["uvicorn"],
    "Nginx":           ["nginx"],

    # --- Banco de dados ---
    "PostgreSQL":      ["postgres"],

    # --- Docker (daemon + desktop + infraestrutura) ---
    "Docker":          ["dockerd", "docker desktop", "com.docker.back",
                        "com.docker.buil", "containerd"],

    # --- Terminal ---
    "Konsole":         ["konsole"],
}

# Subconjunto de apps que notificam abertura e fechamento no Discord.
# Evita spam de aplicativos muito dinâmicos como navegadores e terminais.
APPS_AVISAR_EVENTOS = {
    "Antigravity IDE",
    "VS Code",
    "Ollama",
    "Docker",
    "PostgreSQL",
    "Uvicorn",
}

# Cores dos embeds (decimal RGB)
_COR_VERDE   = 0x2ecc71  # app aberto / startup
_COR_CINZA   = 0x95a5a6  # app fechado
_COR_AMARELO = 0xf39c12  # encerramento
_COR_VERMELHO= 0xe74c3c  # alerta de memória

# Evento de parada — acionado por SIGTERM ou SIGINT para encerramento gracioso.
_parar = threading.Event()


def _handler_sinal(sig: int, frame: object) -> None:
    log.info("Sinal %s recebido; encerrando...", signal.Signals(sig).name)
    _parar.set()


# ---------------------------------------------------------------------------
# Geração de gráfico em subprocesso isolado
# ---------------------------------------------------------------------------

_SCRIPT_GRAFICO = """
import sys, json, io

try:
    import matplotlib
    matplotlib.use('Agg')
    import matplotlib.pyplot as plt
except ImportError:
    sys.exit(2)

try:
    top = json.loads(sys.stdin.read())
    if not top:
        sys.exit(0)

    nomes = [nome[:22] for nome, _ in reversed(top)]
    valores = [rss / (1 << 30) for _, rss in reversed(top)]

    paleta_base = [
        '#5865F2', '#EB459E', '#FEE75C', '#57F287', '#ED4245', '#00B0F4', '#E67E22'
    ]
    cores = [paleta_base[i % len(paleta_base)] for i in range(len(top))]
    cores.reverse()

    fig, ax = plt.subplots(figsize=(6.5, max(2.6, len(top) * 0.6)))
    fig.patch.set_facecolor('#2b2d31')
    ax.set_facecolor('#2b2d31')

    bars = ax.barh(nomes, valores, color=cores, height=0.58)
    ax.bar_label(bars, fmt='%.1f GiB', padding=6,
                 color='#f2f3f5', fontsize=9.5, fontweight='bold')

    ax.set_xlabel('Uso de Memória (GiB)', color='#b5bac1', fontsize=9.5)
    ax.set_title('Maiores Consumidores de RAM', color='#ffffff', fontsize=11, fontweight='bold', pad=12)
    ax.tick_params(colors='#dbdee1', labelsize=9.5)

    for spine in ax.spines.values():
        spine.set_edgecolor('#3f4147')
    ax.spines['top'].set_visible(False)
    ax.spines['right'].set_visible(False)
    ax.xaxis.grid(True, linestyle='--', alpha=0.2, color='#ffffff')
    ax.set_axisbelow(True)

    lim_max = max(valores) if valores else 1
    ax.set_xlim(0, max(lim_max * 1.3, 0.5))

    plt.tight_layout()
    buf = io.BytesIO()
    fig.savefig(buf, format='png', dpi=130, facecolor=fig.get_facecolor(), edgecolor='none')
    plt.close(fig)
    sys.stdout.buffer.write(buf.getvalue())
except Exception as e:
    sys.stderr.write(str(e))
    sys.exit(1)
"""


def gerar_grafico(top: list[tuple[str, int]]) -> bytes | None:
    """Executa a renderização do gráfico em um subprocesso de ciclo curto.

    Ao finalizar, o processo morre e 100% da memória do matplotlib é liberada de volta ao SO.
    """
    if not top:
        return None
    try:
        proc = subprocess.run(
            [sys.executable, "-c", _SCRIPT_GRAFICO],
            input=json.dumps(top).encode("utf-8"),
            capture_output=True,
            timeout=15,
        )
        if proc.returncode == 0 and proc.stdout:
            return proc.stdout
        elif proc.returncode == 2:
            log.warning("matplotlib não instalado — alerta sem gráfico. Instale com: sudo pacman -S python-matplotlib")
        elif proc.returncode != 0:
            log.warning("Erro no subprocesso do gráfico: %s", proc.stderr.decode("utf-8", errors="ignore"))
    except Exception as erro:
        log.warning("Falha ao invocar gerador de gráfico: %s", erro)
    return None


# ---------------------------------------------------------------------------
# Envio ao Discord com tratamento de Rate Limit (HTTP 429)
# ---------------------------------------------------------------------------

def _agora_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _montar_multipart(boundary: str, payload: bytes,
                       imagem: bytes | None) -> bytes:
    """Monta corpo multipart/form-data com embed JSON e PNG opcional."""
    sep = f"--{boundary}".encode()
    fim = f"--{boundary}--".encode()
    partes = [
        sep,
        b'Content-Disposition: form-data; name="payload_json"',
        b"Content-Type: application/json",
        b"",
        payload,
    ]
    if imagem:
        partes += [
            sep,
            b'Content-Disposition: form-data; name="files[0]"; filename="chart.png"',
            b"Content-Type: image/png",
            b"",
            imagem,
        ]
    partes.append(fim)
    return b"\r\n".join(partes)


def _post(corpo: bytes, content_type: str, timeout: int = 10, retentativa: bool = True) -> None:
    """Envia requisição para o Discord com tratamento de Retry-After (429)."""
    if not WEBHOOK_URL:
        return
    req = urllib.request.Request(
        WEBHOOK_URL,
        data=corpo,
        headers={"Content-Type": content_type, "User-Agent": "shinigami/1.0"},
    )
    try:
        urllib.request.urlopen(req, timeout=timeout).read()
    except urllib.error.HTTPError as erro:
        if erro.code == 429 and retentativa:
            retry_after = 2.0
            header_val = erro.headers.get("Retry-After")
            if header_val:
                try:
                    retry_after = float(header_val)
                except ValueError:
                    pass
            log.warning("Rate limit do Discord atingido (429). Aguardando %.2fs para retentar...", retry_after)
            time.sleep(retry_after)
            _post(corpo, content_type, timeout=timeout, retentativa=False)
        else:
            log.warning("Falha HTTP ao enviar para o Discord [%s]: %s", erro.code, erro)
    except Exception as erro:
        log.warning("Falha ao enviar para o Discord: %s", erro)


def enviar_embeds(embeds: list[dict], imagem: bytes | None = None, timeout: int = 10) -> None:
    """Envia embeds ao Discord, agrupando até 10 embeds por request para respeitar o limite."""
    if not embeds:
        return
    log.debug("[Discord] Enviando %d embed(s)", len(embeds))
    if not WEBHOOK_URL:
        return

    # Se houver imagem, despacha o primeiro bloco via multipart
    if imagem:
        boundary = uuid.uuid4().hex
        embeds[0].setdefault("image", {})["url"] = "attachment://chart.png"
        payload = json.dumps({"embeds": embeds[:10]}).encode()
        corpo = _montar_multipart(boundary, payload, imagem)
        _post(corpo, f"multipart/form-data; boundary={boundary}", timeout=timeout)
        embeds = embeds[10:]

    for i in range(0, len(embeds), 10):
        lote = embeds[i:i + 10]
        payload = json.dumps({"embeds": lote}).encode()
        _post(payload, "application/json", timeout=timeout)


def enviar_embed(embed: dict, imagem: bytes | None = None, timeout: int = 10) -> None:
    """Atalho para envio de um único embed."""
    enviar_embeds([embed], imagem=imagem, timeout=timeout)


# ---------------------------------------------------------------------------
# Construtores de embed por tipo de evento
# ---------------------------------------------------------------------------

_FOOTER = {"text": "shinigami • arch"}


def embed_startup() -> dict:
    return {
        "title": "Shinigami iniciado",
        "description": "Monitoramento de memória ativo.",
        "color": _COR_VERDE,
        "timestamp": _agora_iso(),
        "footer": _FOOTER,
    }


def embed_encerrado() -> dict:
    return {
        "title": "Shinigami encerrado",
        "color": _COR_AMARELO,
        "timestamp": _agora_iso(),
        "footer": _FOOTER,
    }


def embed_aberto(app: str, ram: float, swap: float, bytes_usados: int = 0) -> dict:
    fields = [
        {"name": "RAM",  "value": f"{ram:.0f}%",  "inline": True},
        {"name": "Swap", "value": f"{swap:.0f}%", "inline": True},
    ]
    if bytes_usados > 0:
        fields.append({"name": "Consumo inicial", "value": gib(bytes_usados), "inline": True})
    return {
        "title": f"{app} aberto",
        "color": _COR_VERDE,
        "fields": fields,
        "timestamp": _agora_iso(),
        "footer": _FOOTER,
    }


def embed_fechado(app: str, ram: float) -> dict:
    return {
        "title": f"{app} fechado",
        "color": _COR_CINZA,
        "fields": [
            {"name": "RAM", "value": f"{ram:.0f}%", "inline": True},
        ],
        "timestamp": _agora_iso(),
        "footer": _FOOTER,
    }


def embed_alerta(ram: float, swap: float,
                 top: list[tuple[str, int]],
                 com_imagem: bool) -> dict:
    fields = [
        {"name": "Uso de RAM",  "value": f"`{ram:.0f}%`",  "inline": True},
        {"name": "Uso de Swap", "value": f"`{swap:.0f}%`", "inline": True},
    ]

    if not com_imagem:
        linhas = "\n".join(
            f"`{nome:<20}` {rss / (1 << 30):.1f} GiB" for nome, rss in top
        )
        fields.append({
            "name": "Maiores consumidores",
            "value": f"{linhas}",
            "inline": False,
        })

    fields.append({
        "name": "Recomendação",
        "value": "Considere fechar abas do navegador ou reiniciar processos pesados.",
        "inline": False,
    })

    return {
        "title": "Pressão de Memória Detectada",
        "color": _COR_VERMELHO,
        "fields": fields,
        "timestamp": _agora_iso(),
        "footer": _FOOTER,
    }


# ---------------------------------------------------------------------------
# Utilitários de leitura de memória
# ---------------------------------------------------------------------------

def memoria_por_programa() -> dict[str, int]:
    """Soma o RSS de todos os processos de mesmo nome (bytes)."""
    total: dict[str, int] = defaultdict(int)
    for p in psutil.process_iter(["name", "memory_info"]):
        try:
            total[p.info["name"].lower()] += p.info["memory_info"].rss
        except (psutil.NoSuchProcess, psutil.AccessDenied, AttributeError):
            pass
    return total


def apps_abertos(memoria: dict[str, int]) -> dict[str, int]:
    """Retorna {app vigiado: bytes usados} só para os que estão rodando."""
    abertos = {}
    for app, nomes in APPS_VIGIADOS.items():
        usado = sum(memoria.get(n, 0) for n in nomes)
        if usado:
            abertos[app] = usado
    return abertos


def gib(valor: int) -> str:
    """Converte bytes para GiB (base 2, coerente com ferramentas como free -h)."""
    return f"{valor / (1 << 30):.1f} GiB"


# ---------------------------------------------------------------------------
# Loop principal
# ---------------------------------------------------------------------------

def main() -> None:
    signal.signal(signal.SIGTERM, _handler_sinal)
    signal.signal(signal.SIGINT,  _handler_sinal)

    # Inicia com -COOLDOWN para não suprimir alertas caso o boot tenha ocorrido há menos de 5 min
    ultimo_alerta = -float(COOLDOWN)
    memoria = memoria_por_programa()
    abertos_antes = set(apps_abertos(memoria))  # estado inicial, sem avisar
    ausencias: dict[str, int] = defaultdict(int)

    enviar_embed(embed_startup())

    while not _parar.wait(INTERVALO):
        memoria = memoria_por_programa()
        abertos  = apps_abertos(memoria)
        ram  = psutil.virtual_memory().percent
        swap = psutil.swap_memory().percent

        eventos = []

        # Detecção de fechamento com debounce/tolerância (3 ciclos consecutivos)
        for app in abertos_antes.copy():
            if app in abertos:
                ausencias[app] = 0
            else:
                ausencias[app] += 1
                if ausencias[app] >= 3:
                    if app in APPS_AVISAR_EVENTOS:
                        eventos.append(embed_fechado(app, ram))
                    abertos_antes.discard(app)
                    ausencias.pop(app, None)

        # Detecção de abertura (só emite notificação para os apps prioritários)
        for app in set(abertos) - abertos_antes:
            if app in APPS_AVISAR_EVENTOS:
                eventos.append(embed_aberto(app, ram, swap, bytes_usados=abertos.get(app, 0)))
            abertos_antes.add(app)
            ausencias.pop(app, None)

        if eventos:
            enviar_embeds(eventos)

        # Pressão de memória
        agora = time.monotonic()
        if (ram >= LIMITE_RAM or swap >= LIMITE_SWAP) and agora - ultimo_alerta > COOLDOWN:
            top    = sorted(memoria.items(), key=lambda x: x[1], reverse=True)[:5]
            imagem = gerar_grafico(top)
            enviar_embed(embed_alerta(ram, swap, top, imagem is not None), imagem=imagem)
            ultimo_alerta = agora

    # Timeout reduzido (3 s) para não bloquear o encerramento do SO/systemd
    enviar_embed(embed_encerrado(), timeout=3)
    log.info("Encerrado com sucesso.")


if __name__ == "__main__":
    main()
