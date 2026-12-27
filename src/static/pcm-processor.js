/**
 * AudioWorkletProcessor com Ring Buffer (buffer circular) para reprodução
 * PCM estéreo/mono em tempo real com baixa latência.
 *
 * Características:
 * - Suporta amostras PCM int16 (little-endian) e float32 interleaved.
 * - Pre-buffer configurável antes de iniciar a saída (evita cliques iniciais).
 * - Prevenção de latency drift: se o buffer ultrapassar `maxFrames`, descarta
 *   os frames mais antigos até retornar a `targetFrames`.
 * - Fade-out suave em underrun para evitar estalos audíveis.
 * - Telemetria periódica enviada à main thread via `port.postMessage`.
 */

class PcmRingBuffer {
  /**
   * @param {number} capacityFrames Capacidade máxima em frames.
   * @param {number} channels Número de canais de áudio (1 ou 2).
   */
  constructor(capacityFrames, channels) {
    this.capacityFrames = Math.max(1024, capacityFrames | 0);
    this.channels = Math.max(1, channels | 0);
    this.buffers = Array.from(
      { length: this.channels },
      () => new Float32Array(this.capacityFrames),
    );
    this.readIndex = 0;
    this.writeIndex = 0;
    this.availableFrames = 0;
    this.overflowCount = 0;
  }

  clear() {
    this.readIndex = 0;
    this.writeIndex = 0;
    this.availableFrames = 0;
  }

  /**
   * Escreve amostras PCM interleaved no buffer circular.
   * @param {Int16Array | Float32Array} samples Array interleaved.
   * @param {number} inputChannels Quantidade de canais de entrada.
   * @param {boolean} isInt16 Se verdadeiro, converte int16 -> float32 [-1, 1].
   * @param {number} maxFrames Limite suave para controle de drift.
   * @param {number} targetFrames Alvo ao descartar frames excedentes.
   */
  writeInterleaved(samples, inputChannels, isInt16, maxFrames, targetFrames) {
    const safeChannels = Math.max(1, inputChannels | 0);
    const frameCount = Math.floor(samples.length / safeChannels);
    if (frameCount <= 0) {
      return;
    }

    const scale = isInt16 ? 1.0 / 32768.0 : 1.0;

    // Se a entrada exceder a capacidade total, mantém apenas os frames mais recentes.
    let startFrame = 0;
    if (frameCount > this.capacityFrames) {
      startFrame = frameCount - this.capacityFrames;
      this.overflowCount += 1;
      this.clear();
    }

    let writeIdx = this.writeIndex;
    for (let f = startFrame; f < frameCount; f++) {
      const base = f * safeChannels;
      for (let ch = 0; ch < this.channels; ch++) {
        const srcCh = ch < safeChannels ? ch : 0;
        this.buffers[ch][writeIdx] = samples[base + srcCh] * scale;
      }
      writeIdx += 1;
      if (writeIdx >= this.capacityFrames) {
        writeIdx = 0;
      }
    }

    const written = frameCount - startFrame;
    this.writeIndex = writeIdx;
    this.availableFrames += written;

    // Caso o writeIndex tenha ultrapassado o readIndex, descarta os mais antigos.
    if (this.availableFrames > this.capacityFrames) {
      const excess = this.availableFrames - this.capacityFrames;
      this._advanceRead(excess);
      this.overflowCount += 1;
    }

    // Controle suave de drift: evita atraso progressivo após pequenos engasgos.
    if (maxFrames > 0 && this.availableFrames > maxFrames) {
      const drop = this.availableFrames - Math.max(0, targetFrames);
      if (drop > 0) {
        this._advanceRead(drop);
        this.overflowCount += 1;
      }
    }
  }

  /**
   * Lê `frameCount` frames do ring buffer para os buffers de saída do Web Audio.
   * @param {Float32Array[]} outputChannels Canais de saída.
   * @returns {number} Quantidade de frames efetivamente lidos.
   */
  readPlanar(outputChannels) {
    const outFrames = outputChannels[0].length;
    const toRead = Math.min(outFrames, this.availableFrames);
    const numOutChannels = outputChannels.length;

    let readIdx = this.readIndex;
    for (let i = 0; i < toRead; i++) {
      for (let ch = 0; ch < numOutChannels; ch++) {
        const srcBuf = this.buffers[ch < this.channels ? ch : 0];
        outputChannels[ch][i] = srcBuf[readIdx];
      }
      readIdx += 1;
      if (readIdx >= this.capacityFrames) {
        readIdx = 0;
      }
    }

    this.readIndex = readIdx;
    this.availableFrames -= toRead;

    // Preenche o restante com silêncio caso não haja frames suficientes.
    if (toRead < outFrames) {
      for (let ch = 0; ch < numOutChannels; ch++) {
        outputChannels[ch].fill(0, toRead);
      }
    }

    return toRead;
  }

  _advanceRead(frames) {
    this.readIndex = (this.readIndex + frames) % this.capacityFrames;
    this.availableFrames -= frames;
    if (this.availableFrames < 0) {
      this.availableFrames = 0;
    }
  }
}

class PcmRingBufferProcessor extends AudioWorkletProcessor {
  static get parameterDescriptors() {
    return [
      {
        name: "gain",
        defaultValue: 1.0,
        minValue: 0.0,
        maxValue: 2.0,
        automationRate: "k-rate",
      },
    ];
  }

  constructor() {
    super();

    this.streamSampleRate = sampleRate;
    this.streamChannels = 2;
    this.sampleFormat = "int16";

    // Janela padrão de baixa latência: pré-buffer ~45ms, alvo ~55ms, teto ~140ms.
    this.prebufferFrames = Math.round(sampleRate * 0.045);
    this.targetFrames = Math.round(sampleRate * 0.055);
    this.maxFrames = Math.round(sampleRate * 0.14);
    this.ringCapacityFrames = Math.round(sampleRate * 0.5);

    this.ringBuffer = new PcmRingBuffer(this.ringCapacityFrames, this.streamChannels);
    this.isPrimed = false;
    this.underrunCount = 0;
    this.lastSamples = [0, 0];
    this.peakLevel = 0;

    this.framesSinceReport = 0;
    this.reportIntervalFrames = Math.max(128, Math.round(sampleRate * 0.15));

    this.port.onmessage = (event) => this._handleMessage(event.data);
  }

  _handleMessage(msg) {
    if (!msg || typeof msg !== "object") {
      return;
    }

    if (msg.type === "config") {
      this.streamSampleRate = Number(msg.sampleRate) || sampleRate;
      this.streamChannels = Math.max(1, Math.min(2, Number(msg.channels) || 2));
      this.sampleFormat = msg.sampleFormat === "float32" ? "float32" : "int16";

      this.prebufferFrames = Math.round(this.streamSampleRate * 0.045);
      this.targetFrames = Math.round(this.streamSampleRate * 0.055);
      this.maxFrames = Math.round(this.streamSampleRate * 0.14);
      this.ringCapacityFrames = Math.round(this.streamSampleRate * 0.5);
      this.reportIntervalFrames = Math.max(128, Math.round(sampleRate * 0.15));

      this.ringBuffer = new PcmRingBuffer(this.ringCapacityFrames, this.streamChannels);
      this.isPrimed = false;
      this.underrunCount = 0;
      return;
    }

    if (msg.type === "reset") {
      this.ringBuffer.clear();
      this.isPrimed = false;
      this.lastSamples = [0, 0];
      return;
    }

    if (msg.type === "pcm" && msg.buffer instanceof ArrayBuffer) {
      const isInt16 = this.sampleFormat === "int16";
      const samples = isInt16
        ? new Int16Array(msg.buffer)
        : new Float32Array(msg.buffer);

      this.ringBuffer.writeInterleaved(
        samples,
        this.streamChannels,
        isInt16,
        this.maxFrames,
        this.targetFrames,
      );
    }
  }

  process(_inputs, outputs, parameters) {
    const output = outputs[0];
    if (!output || output.length === 0) {
      return true;
    }

    const outFrames = output[0].length;
    const gainValue = parameters.gain[0];

    if (!this.isPrimed) {
      if (this.ringBuffer.availableFrames >= this.prebufferFrames) {
        this.isPrimed = true;
      } else {
        for (let ch = 0; ch < output.length; ch++) {
          output[ch].fill(0);
        }
        this._maybeReportTelemetry(outFrames);
        return true;
      }
    }

    const framesRead = this.ringBuffer.readPlanar(output);

    // Aplica ganho e suaviza transição em caso de underrun parcial.
    for (let ch = 0; ch < output.length; ch++) {
      const channelData = output[ch];
      for (let i = 0; i < framesRead; i++) {
        const sample = channelData[i] * gainValue;
        channelData[i] = sample;
        const abs = sample < 0 ? -sample : sample;
        if (abs > this.peakLevel) {
          this.peakLevel = abs;
        }
      }
      if (framesRead < outFrames && framesRead > 0) {
        const last = channelData[framesRead - 1];
        const fadeLen = Math.min(32, outFrames - framesRead);
        for (let i = 0; i < fadeLen; i++) {
          channelData[framesRead + i] = last * (1.0 - (i + 1) / fadeLen);
        }
      }
      this.lastSamples[ch] = channelData[outFrames - 1] || 0;
    }

    if (framesRead < outFrames) {
      this.underrunCount += 1;
      this.isPrimed = false;
    }

    this._maybeReportTelemetry(outFrames);
    return true;
  }

  _maybeReportTelemetry(processedFrames) {
    this.framesSinceReport += processedFrames;
    if (this.framesSinceReport < this.reportIntervalFrames) {
      return;
    }
    this.framesSinceReport = 0;

    const bufferedFrames = this.ringBuffer.availableFrames;
    const bufferedMs = (bufferedFrames / this.streamSampleRate) * 1000.0;
    const peak = Math.min(1.0, this.peakLevel);
    this.peakLevel = 0;

    this.port.postMessage({
      type: "telemetry",
      bufferedFrames,
      bufferedMs,
      capacityFrames: this.ringBuffer.capacityFrames,
      underruns: this.underrunCount,
      overflows: this.ringBuffer.overflowCount,
      isPrimed: this.isPrimed,
      peakLevel: peak,
    });
  }
}

registerProcessor("pcm-ring-buffer-processor", PcmRingBufferProcessor);
