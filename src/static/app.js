/**
 * Cliente Web para reprodução PCM em tempo real via WebSocket + AudioWorklet.
 */

(() => {
  "use strict";

  const statusBadge = document.getElementById("statusBadge");
  const statusText = document.getElementById("statusText");
  const toggleBtn = document.getElementById("toggleBtn");
  const volumeSlider = document.getElementById("volumeSlider");
  const volumeValue = document.getElementById("volumeValue");
  const sampleRateValue = document.getElementById("sampleRateValue");
  const bufferValue = document.getElementById("bufferValue");
  const formatValue = document.getElementById("formatValue");
  const healthValue = document.getElementById("healthValue");
  const deviceValue = document.getElementById("deviceValue");
  const noticeText = document.getElementById("noticeText");

  const STATE_LABELS = {
    connected: "Conectado",
    reconnecting: "Reconectando",
    disconnected: "Desconectado",
  };

  let isStreamingWanted = false;
  let audioContext = null;
  let workletNode = null;
  let websocket = null;
  let reconnectTimer = null;
  let reconnectAttempt = 0;
  let pingTimer = null;
  let lastHandshake = null;

  function setStatus(state, message = null, noticeKind = "") {
    statusBadge.dataset.state = state;
    statusText.textContent = STATE_LABELS[state] || "Desconectado";

    if (message !== null) {
      noticeText.textContent = message;
      noticeText.dataset.kind = noticeKind;
    }
  }

  function updateToggleButton() {
    toggleBtn.dataset.active = String(isStreamingWanted);
    toggleBtn.textContent = isStreamingWanted ? "Parar Áudio" : "Iniciar Áudio";
  }

  function getGainFromSlider() {
    return Number(volumeSlider.value) / 100.0;
  }

  function applyGain() {
    const percent = Number(volumeSlider.value);
    volumeValue.textContent = `${percent}%`;
    if (workletNode && audioContext) {
      const gainParam = workletNode.parameters.get("gain");
      if (gainParam) {
        gainParam.setTargetAtTime(getGainFromSlider(), audioContext.currentTime, 0.015);
      }
    }
  }

  async function ensureAudioGraph(targetSampleRate = null) {
    const AudioCtx = window.AudioContext || window.webkitAudioContext;
    if (!AudioCtx) {
      throw new Error("Este navegador não suporta Web Audio API.");
    }

    if (!audioContext || audioContext.state === "closed") {
      const options = { latencyHint: "interactive" };
      if (targetSampleRate) {
        options.sampleRate = targetSampleRate;
      }
      audioContext = new AudioCtx(options);
    }

    if (!audioContext.audioWorklet) {
      throw new Error(
        "AudioWorklet não disponível. Acesse via http://localhost (túnel ADB) ou HTTPS.",
      );
    }

    if (!workletNode) {
      await audioContext.audioWorklet.addModule("/static/pcm-processor.js");
      workletNode = new AudioWorkletNode(audioContext, "pcm-ring-buffer-processor", {
        numberOfInputs: 0,
        numberOfOutputs: 1,
        outputChannelCount: [2],
      });
      workletNode.port.onmessage = handleWorkletMessage;
      workletNode.connect(audioContext.destination);
      applyGain();
    }

    if (audioContext.state === "suspended") {
      await audioContext.resume();
    }
  }

  function handleWorkletMessage(event) {
    const msg = event.data;
    if (!msg || msg.type !== "telemetry") {
      return;
    }

    bufferValue.textContent = `${msg.bufferedMs.toFixed(1)} ms`;
    healthValue.textContent = `${msg.underruns} / ${msg.overflows}`;
  }

  function buildWebSocketUrl() {
    const protocol = window.location.protocol === "https:" ? "wss:" : "ws:";
    return `${protocol}//${window.location.host}/ws/audio`;
  }

  function clearTimers() {
    if (reconnectTimer !== null) {
      window.clearTimeout(reconnectTimer);
      reconnectTimer = null;
    }
    if (pingTimer !== null) {
      window.clearInterval(pingTimer);
      pingTimer = null;
    }
  }

  function closeWebSocket() {
    if (websocket) {
      websocket.onopen = null;
      websocket.onmessage = null;
      websocket.onerror = null;
      websocket.onclose = null;
      if (
        websocket.readyState === WebSocket.OPEN ||
        websocket.readyState === WebSocket.CONNECTING
      ) {
        websocket.close(1000, "Client stopped");
      }
      websocket = null;
    }
  }

  function scheduleReconnect() {
    if (!isStreamingWanted) {
      return;
    }
    clearTimers();
    reconnectAttempt += 1;
    const delayMs = Math.min(4000, 500 * Math.pow(2, Math.min(reconnectAttempt - 1, 3)));
    setStatus(
      "reconnecting",
      `Conexão perdida. Tentando reconectar em ${(delayMs / 1000).toFixed(1)} s...`,
      "warn",
    );
    reconnectTimer = window.setTimeout(() => {
      reconnectTimer = null;
      connectWebSocket();
    }, delayMs);
  }

  async function handleHandshake(payload) {
    lastHandshake = payload;
    const streamRate = Number(payload.sample_rate) || 48000;
    const channels = Number(payload.channels) || 2;
    const sampleFormat = payload.sample_format === "float32" ? "float32" : "int16";

    // Se a taxa do servidor diferir da taxa do AudioContext, recria o contexto quando possível.
    if (audioContext && audioContext.sampleRate !== streamRate) {
      try {
        workletNode?.disconnect();
        workletNode = null;
        await audioContext.close();
        audioContext = null;
        await ensureAudioGraph(streamRate);
      } catch {
        // Alguns dispositivos móveis travam a taxa de hardware; segue com a taxa atual.
        await ensureAudioGraph();
      }
    } else {
      await ensureAudioGraph(streamRate);
    }

    workletNode.port.postMessage({
      type: "config",
      sampleRate: streamRate,
      channels,
      sampleFormat,
    });

    const channelLabel = channels === 1 ? "Mono" : "Estéreo";
    sampleRateValue.textContent = `${streamRate} Hz`;
    formatValue.textContent = `${sampleFormat.toUpperCase()} / ${channelLabel}`;
    deviceValue.textContent = payload.device_name || "Saída padrão do Windows";

    if (audioContext && audioContext.sampleRate !== streamRate) {
      setStatus(
        "connected",
        `Aviso: navegador em ${audioContext.sampleRate} Hz e PC em ${streamRate} Hz.`,
        "warn",
      );
    } else {
      setStatus("connected", "Transmitindo áudio em tempo real via USB.");
    }
  }

  function connectWebSocket() {
    if (!isStreamingWanted) {
      return;
    }

    closeWebSocket();
    const ws = new WebSocket(buildWebSocketUrl());
    ws.binaryType = "arraybuffer";
    websocket = ws;

    ws.onopen = () => {
      reconnectAttempt = 0;
      setStatus("connected", "Conectado ao PC. Aguardando metadados de áudio...");

      if (pingTimer !== null) {
        window.clearInterval(pingTimer);
      }
      pingTimer = window.setInterval(() => {
        if (ws.readyState === WebSocket.OPEN) {
          ws.send("ping");
        }
      }, 10000);
    };

    ws.onmessage = async (event) => {
      if (typeof event.data === "string") {
        try {
          const payload = JSON.parse(event.data);
          if (payload.type === "handshake") {
            await handleHandshake(payload);
          }
        } catch (err) {
          console.error("Erro ao processar mensagem JSON:", err);
        }
        return;
      }

      if (event.data instanceof ArrayBuffer && workletNode) {
        // Transferência zero-copy do ArrayBuffer para a thread de áudio.
        workletNode.port.postMessage(
          { type: "pcm", buffer: event.data },
          [event.data],
        );
      }
    };

    ws.onerror = () => {
      if (isStreamingWanted) {
        setStatus("reconnecting", "Erro no WebSocket. Verificando conexão USB...", "warn");
      }
    };

    ws.onclose = () => {
      if (pingTimer !== null) {
        window.clearInterval(pingTimer);
        pingTimer = null;
      }
      if (isStreamingWanted) {
        scheduleReconnect();
      } else {
        setStatus("disconnected", "Reprodução interrompida.");
      }
    };
  }

  async function startStreaming() {
    isStreamingWanted = true;
    updateToggleButton();
    setStatus("reconnecting", "Inicializando motor de áudio...");

    try {
      await ensureAudioGraph(lastHandshake?.sample_rate || null);
      connectWebSocket();
    } catch (err) {
      isStreamingWanted = false;
      updateToggleButton();
      setStatus("disconnected", err.message || "Falha ao iniciar áudio.", "error");
    }
  }

  function stopStreaming() {
    isStreamingWanted = false;
    updateToggleButton();
    clearTimers();
    closeWebSocket();

    if (workletNode) {
      workletNode.port.postMessage({ type: "reset" });
    }
    bufferValue.textContent = "-- ms";
    setStatus("disconnected", "Reprodução interrompida.");
  }

  toggleBtn.addEventListener("click", () => {
    if (isStreamingWanted) {
      stopStreaming();
    } else {
      startStreaming();
    }
  });

  volumeSlider.addEventListener("input", applyGain);

  window.addEventListener("beforeunload", () => {
    isStreamingWanted = false;
    clearTimers();
    closeWebSocket();
    if (audioContext && audioContext.state !== "closed") {
      audioContext.close().catch(() => {});
    }
  });

  // Mantém a tela inicial limpa com o valor de volume atual.
  applyGain();
})();
