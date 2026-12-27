# PC-to-Phone USB Audio Streamer

Use o seu smartphone Android conectado via cabo USB como caixa de som de baixa latência para um PC com Windows.

O áudio do sistema é capturado via **WASAPI Loopback** (`PyAudioWPatch`), transmitido em PCM bruto sobre **WebSocket** através de um túnel USB (`adb reverse`), e reproduzido no navegador do celular com **Web Audio API** + **AudioWorklet** (buffer circular/ring buffer).

---

## Arquitetura

```text
Windows (Saída de Áudio)
   │  WASAPI Loopback (PCM 16-bit / Float32, blocos de 10–20 ms)
   ▼
PyAudioWPatch (Thread de alta prioridade)
   │  loop.call_soon_threadsafe() -> asyncio.Queue (drop oldest)
   ▼
FastAPI + WebSocket (uvicorn)  ───[ http://localhost:8080 ]───┐
   │  Túnel USB: adb reverse tcp:8080 tcp:8080                │
   ▼                                                          │
Navegador Android (AudioWorklet + Ring Buffer circular) ◄─────┘
```

---

## Pré-requisitos

- **Windows 10 ou 11** com saída de áudio ativa.
- **Python 3.10+**.
- **Android Platform-Tools (`adb`)** disponível no `PATH` (opcional se você executar o túnel manualmente, mas recomendado para automação).
- Cabo USB de dados conectado ao smartphone Android.

---

## 1. Criar ambiente virtual (`venv`) e instalar dependências

Abra o PowerShell na pasta `usb-audio-streamer`:

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
pip install -r requirements.txt
```

> **Dica:** Se o PowerShell bloquear a execução de scripts, rode uma vez:
> ```powershell
> Set-ExecutionPolicy -ExecutionPolicy RemoteSigned -Scope CurrentUser
> ```

---

## 2. Ativar a Depuração USB no Android

1. No celular, abra **Configurações → Sobre o telefone**.
2. Toque **7 vezes** em **Número da versão** (ou *Número da compilação*) até ativar as **Opções do desenvolvedor**.
3. Volte em **Configurações → Sistema → Opções do desenvolvedor** (o caminho pode variar conforme o fabricante).
4. Ative **Depuração USB**.
5. Conecte o celular ao PC com o cabo USB.
6. Ao aparecer o pop-up **"Permitir depuração USB?"**, marque **"Sempre permitir neste computador"** e toque em **Permitir**.
7. (Opcional) Confirme no terminal que o dispositivo aparece como `device`:
   ```powershell
   adb devices
   ```

---

## 3. Executar o projeto

### Opção rápida (1 clique no Windows)
Dê **duplo clique em `start.bat`**. Ele automaticamente:
1. Adiciona o `adb` instalado pelo WinGet ao `PATH` (se ainda não estiver).
2. Encerra qualquer instância anterior usando a porta `8080` (reinício limpo ao trocar de celular).
3. Inicia o servidor e ativa o túnel `adb reverse tcp:8080 tcp:8080`.

### Opção manual (com `venv` ativado)

```powershell
python -m src.main
```

Ao iniciar, o servidor irá:
1. Verificar o `adb` no `PATH` e criar automaticamente `adb reverse tcp:8080 tcp:8080`.
2. Detectar o dispositivo de saída padrão do Windows (WASAPI Loopback).
3. Iniciar o servidor HTTP/WebSocket em `http://127.0.0.1:8080`.

Agora, no navegador do celular (ex.: Chrome), abra:

```text
http://localhost:8080
```

Toque em **Iniciar Áudio** para desbloquear o `AudioContext` e começar a ouvir o som do PC pelo celular.

---

## Opções de Linha de Comando (CLI)

| Flag | Padrão | Descrição |
|------|--------|-----------|
| `--list-devices` | — | Lista todos os dispositivos WASAPI Loopback e encerra |
| `--device <id\|nome>` | Padrão do Windows | Seleciona dispositivo por índice ou trecho do nome |
| `--port <porta>` | `8080` | Porta HTTP/WebSocket do servidor |
| `--host <endereço>` | `127.0.0.1` | Endereço de bind do servidor |
| `--format <int16\|float32>` | `int16` | Formato PCM enviado via WebSocket |
| `--chunk-ms <5-100>` | `15` | Duração de cada bloco capturado em milissegundos |
| `--queue-size <N>` | `8` | Máximo de blocos por cliente antes de descartar os mais antigos |
| `--no-adb` | `False` | Desativa a configuração automática do `adb reverse` |
| `--adb-serial <serial>` | — | Escolhe o dispositivo Android quando há mais de um conectado |
| `--log-level <nível>` | `INFO` | Nível de log (`DEBUG`, `INFO`, `WARNING`, `ERROR`, `CRITICAL`) |

Exemplos:

```powershell
# Listar dispositivos loopback disponíveis
python -m src.main --list-devices

# Escolher um dispositivo específico e usar float32 com blocos de 10 ms
python -m src.main --device "Alto-falantes" --format float32 --chunk-ms 10

# Executar sem automação ADB (túnel manual)
python -m src.main --no-adb --port 8080
```

---

## Testes unitários

```powershell
python -m unittest discover -s tests -v
```

Ou com `pytest`:

```powershell
pytest -v
```

---

## Estrutura do Projeto

```text
usb-audio-streamer/
├── .gitignore                # Ignora .venv, cache e arquivos temporários
├── LICENSE                   # Licença MIT
├── README.md                 # Instruções de instalação, setup do ADB e uso
├── requirements.txt          # Dependências do projeto
├── start.bat                 # Atalho 1-clique (ADB automático + reinício limpo)
├── src/
│   ├── __init__.py
│   ├── main.py               # Ponto de entrada (CLI + inicialização do servidor)
│   ├── config.py             # Dataclasses de configuração (porta, buffer, dispositivo)
│   ├── audio_capture.py      # Abstração do WASAPI Loopback com downmix automático
│   ├── adb_manager.py        # Automação e validação do túnel `adb reverse`
│   ├── server.py             # Rotas HTTP e endpoint WebSocket
│   └── static/
│       ├── index.html        # Interface web responsiva (tema claro/escuro)
│       ├── app.js            # Lógica WebSocket, controles, VU meter e tema
│       ├── pcm-processor.js  # AudioWorkletProcessor com ring buffer circular
│       └── lion-mascot.jpg   # Mascote da interface
└── tests/
    └── test_config.py        # Testes unitários (configurações, ADB, downmix e fila)
```
