/**
 * Cliente Web para reprodução PCM em tempo real via WebSocket + AudioWorklet.
 */

(() => {
  "use strict";

  const statusBadge = document.getElementById("statusBadge");
  const statusText = document.getElementById("statusText");
  const heroStage = document.getElementById("heroStage");
  const toggleBtn = document.getElementById("toggleBtn");
  const toggleBtnLabel = document.getElementById("toggleBtnLabel");
  const toggleIconPlay = document.getElementById("toggleIconPlay");
  const toggleIconStop = document.getElementById("toggleIconStop");
  const muteBtn = document.getElementById("muteBtn");
  const themeBtn = document.getElementById("themeBtn");
  const themeColorMeta = document.getElementById("themeColorMeta");
  const iconMoon = document.getElementById("iconMoon");
  const iconSun = document.getElementById("iconSun");
  const resetBtn = document.getElementById("resetBtn");
  const iconVolOn = document.getElementById("iconVolOn");
  const iconVolMuted = document.getElementById("iconVolMuted");
  const volumeSlider = document.getElementById("volumeSlider");
  const volumeValue = document.getElementById("volumeValue");
  const meterFill = document.getElementById("meterFill");
  const bufferFill = document.getElementById("bufferFill");
  const healthFill = document.getElementById("healthFill");
  const meterDbValue = document.getElementById("meterDbValue");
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
  let isMuted = false;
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
    heroStage.dataset.playing = String(state === "connected" && isStreamingWanted);

    if (message !== null) {
      noticeText.textContent = message;
      noticeText.dataset.kind = noticeKind;
    }
  }

  function updateToggleButton() {
    toggleBtn.dataset.active = String(isStreamingWanted);
    toggleBtnLabel.textContent = isStreamingWanted ? "Parar Áudio" : "Iniciar Áudio";
    toggleIconPlay.hidden = isStreamingWanted;
    toggleIconStop.hidden = !isStreamingWanted;
  }

  function syncSliderVisuals() {
    volumeSlider.style.setProperty("--attr-min", volumeSlider.min || "0");
    volumeSlider.style.setProperty("--attr-max", volumeSlider.max || "150");
    volumeSlider.style.setProperty("--control-value", volumeSlider.value);

    const percent = Number(volumeSlider.value);
    const label = isMuted ? `${percent}% (mudo)` : `${percent}%`;
    volumeValue.textContent = isMuted ? "Mudo" : `${percent}%`;
    volumeSlider.setAttribute("aria-valuetext", label);
  }

  function getGainFromControls() {
    if (isMuted) {
      return 0.0;
    }
    return Number(volumeSlider.value) / 100.0;
  }

  function applyGain() {
    syncSliderVisuals();
    if (workletNode && audioContext) {
      const gainParam = workletNode.parameters.get("gain");
      if (gainParam) {
        gainParam.setTargetAtTime(getGainFromControls(), audioContext.currentTime, 0.015);
      }
    }
  }

  function applyTheme(theme) {
    const isDark = theme === "dark";
    document.documentElement.dataset.theme = isDark ? "dark" : "light";
    if (themeColorMeta) {
      themeColorMeta.setAttribute("content", isDark ? "#0d1713" : "#cdefdc");
    }
    if (themeBtn) {
      themeBtn.setAttribute("aria-pressed", String(isDark));
      themeBtn.setAttribute("aria-label", isDark ? "Ativar modo claro" : "Ativar modo escuro");
    }
    if (iconMoon && iconSun) {
      iconMoon.hidden = isDark;
      iconSun.hidden = !isDark;
    }
  }

  function updateMuteUi() {
    muteBtn.setAttribute("aria-pressed", String(isMuted));
    muteBtn.setAttribute("aria-label", isMuted ? "Reativar áudio" : "Silenciar áudio");
    // Mostra sempre o ícone inverso do estado atual (ação que o clique vai executar).
    iconVolMuted.hidden = isMuted;
    iconVolOn.hidden = !isMuted;
    applyGain();
  }

  function resetMeter() {
    meterFill.style.transform = "scaleX(0)";
    bufferFill.style.transform = "scaleX(0)";
    healthFill.style.transform = "scaleX(1)";
    meterDbValue.textContent = "-- dB";
  }

  function updateMeter(peakLevel, bufferedMs, underruns, overflows) {
    const level = Math.max(0, Math.min(1, Number(peakLevel) || 0));
    meterFill.style.transform = `scaleX(${level.toFixed(3)})`;

    const bufRatio = Math.max(0, Math.min(1, (Number(bufferedMs) || 0) / 140));
    bufferFill.style.transform = `scaleX(${bufRatio.toFixed(3)})`;

    const drops = (Number(underruns) || 0) + (Number(overflows) || 0);
    const healthRatio = Math.max(0.15, 1 - Math.min(drops, 20) / 25);
    healthFill.style.transform = `scaleX(${healthRatio.toFixed(3)})`;

    if (level < 0.001) {
      meterDbValue.textContent = "Silêncio";
      return;
    }
    const db = 20 * Math.log10(level);
    meterDbValue.textContent = `${Math.max(-60, db).toFixed(0)} dB`;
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
    updateMeter(msg.peakLevel, msg.bufferedMs, msg.underruns, msg.overflows);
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
      `Opa, perdi o sinal! Reconectando em ${(delayMs / 1000).toFixed(1)} s...`,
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

    if (audioContext && audioContext.sampleRate !== streamRate) {
      try {
        workletNode?.disconnect();
        workletNode = null;
        await audioContext.close();
        audioContext = null;
        await ensureAudioGraph(streamRate);
      } catch {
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
        `Conectado! Navegador em ${audioContext.sampleRate} Hz e PC em ${streamRate} Hz.`,
        "warn",
      );
    } else {
      setStatus("connected", "Som rolando liso! Áudio do PC em tempo real via USB.");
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
      setStatus("connected", "Conectado ao PC! Preparando os primeiros frames de áudio.");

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
        workletNode.port.postMessage(
          { type: "pcm", buffer: event.data },
          [event.data],
        );
      }
    };

    ws.onerror = () => {
      if (isStreamingWanted) {
        setStatus("reconnecting", "Erro no WebSocket. Verificando o cabo USB...", "warn");
      }
    };

    ws.onclose = () => {
      if (pingTimer !== null) {
        window.clearInterval(pingTimer);
        pingTimer = null;
      }
      resetMeter();
      if (isStreamingWanted) {
        scheduleReconnect();
      } else {
        setStatus("disconnected", "Pronto pro som! Toque em Iniciar Áudio quando quiser ouvir.");
      }
    };
  }

  async function startStreaming() {
    isStreamingWanted = true;
    updateToggleButton();
    setStatus("reconnecting", "Colocando os fones... Inicializando motor de áudio.");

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
    resetMeter();

    if (workletNode) {
      workletNode.port.postMessage({ type: "reset" });
    }
    bufferValue.textContent = "-- ms";
    setStatus("disconnected", "Pausado! Toque em Iniciar Áudio para continuar.");
  }

  toggleBtn.addEventListener("click", () => {
    if (isStreamingWanted) {
      stopStreaming();
    } else {
      startStreaming();
    }
  });

  muteBtn.addEventListener("click", () => {
    isMuted = !isMuted;
    updateMuteUi();
  });

  if (themeBtn) {
    themeBtn.addEventListener("click", () => {
      const next = document.documentElement.dataset.theme === "dark" ? "light" : "dark";
      applyTheme(next);
      try {
        localStorage.setItem("usb-audio-theme", next);
      } catch {
        // Ignora caso localStorage esteja indisponível.
      }
    });
  }

  resetBtn.addEventListener("click", () => {
    if (workletNode) {
      workletNode.port.postMessage({ type: "reset" });
      bufferValue.textContent = "0.0 ms";
      bufferFill.style.transform = "scaleX(0)";
    }
    if (isStreamingWanted) {
      setStatus("connected", "Buffer limpo! Sincronizando com a menor latência.");
    }
  });

  volumeSlider.addEventListener("input", () => {
    if (isMuted && Number(volumeSlider.value) > 0) {
      isMuted = false;
      updateMuteUi();
      return;
    }
    applyGain();
  });

  window.addEventListener("beforeunload", () => {
    isStreamingWanted = false;
    clearTimers();
    closeWebSocket();
    if (audioContext && audioContext.state !== "closed") {
      audioContext.close().catch(() => {});
    }
  });

  applyTheme(document.documentElement.dataset.theme || "light");
  updateToggleButton();
  updateMuteUi();
})();
