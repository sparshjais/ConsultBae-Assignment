/**
 * recorder.js — Browser audio recording using MediaRecorder API
 * Handles: start/stop recording, waveform visualization, blob → form submission
 */

let mediaRecorder = null;
let audioChunks   = [];
let timerInterval = null;
let secondsElapsed = 0;
let analyserNode  = null;
let animFrameId   = null;
let currentMode   = 'record'; // 'record' | 'upload'

// ── Tab switching ──────────────────────────────────────────────────────────────
function switchTab(mode) {
  currentMode = mode;
  document.querySelectorAll('.tab').forEach(t => {
    t.classList.toggle('active', t.id === 'tab-' + mode);
    t.setAttribute('aria-selected', t.id === 'tab-' + mode);
  });
  document.querySelectorAll('.tab-panel').forEach(p => {
    p.classList.toggle('active', p.id === 'panel-' + mode);
  });
}

// ── Waveform drawing ───────────────────────────────────────────────────────────
function drawWaveform(analyser) {
  const canvas  = document.getElementById('waveform');
  if (!canvas) return;
  const ctx     = canvas.getContext('2d');
  const bufLen  = analyser.frequencyBinCount;
  const dataArr = new Uint8Array(bufLen);

  function draw() {
    animFrameId = requestAnimationFrame(draw);
    analyser.getByteTimeDomainData(dataArr);

    ctx.clearRect(0, 0, canvas.width, canvas.height);

    // Background
    ctx.fillStyle = '#ffffff';
    ctx.fillRect(0, 0, canvas.width, canvas.height);

    // Wave line
    ctx.lineWidth   = 1.5;
    ctx.strokeStyle = '#111111';
    ctx.beginPath();

    const sliceW = canvas.width / bufLen;
    let x = 0;
    for (let i = 0; i < bufLen; i++) {
      const v = dataArr[i] / 128.0;
      const y = (v * canvas.height) / 2;
      if (i === 0) ctx.moveTo(x, y);
      else         ctx.lineTo(x, y);
      x += sliceW;
    }
    ctx.lineTo(canvas.width, canvas.height / 2);
    ctx.stroke();
  }
  draw();
}

function stopWaveform() {
  if (animFrameId) {
    cancelAnimationFrame(animFrameId);
    animFrameId = null;
  }
  // Draw flat line
  const canvas = document.getElementById('waveform');
  if (canvas) {
    const ctx = canvas.getContext('2d');
    ctx.clearRect(0, 0, canvas.width, canvas.height);
    ctx.fillStyle = '#ffffff';
    ctx.fillRect(0, 0, canvas.width, canvas.height);
    ctx.strokeStyle = '#dddddd';
    ctx.lineWidth = 1;
    ctx.beginPath();
    ctx.moveTo(0, canvas.height / 2);
    ctx.lineTo(canvas.width, canvas.height / 2);
    ctx.stroke();
  }
}

// ── Timer ──────────────────────────────────────────────────────────────────────
function startTimer() {
  secondsElapsed = 0;
  timerInterval  = setInterval(() => {
    secondsElapsed++;
    const m = String(Math.floor(secondsElapsed / 60)).padStart(2, '0');
    const s = String(secondsElapsed % 60).padStart(2, '0');
    const el = document.getElementById('timer');
    if (el) el.textContent = `${m}:${s}`;
  }, 1000);
}

function stopTimer() {
  clearInterval(timerInterval);
  timerInterval = null;
}

// ── Recording ──────────────────────────────────────────────────────────────────
async function startRecording() {
  if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) {
    alert('Your browser does not support audio recording. Please use Chrome or Firefox.');
    return;
  }

  try {
    const stream   = await navigator.mediaDevices.getUserMedia({ audio: true });
    const audioCtx = new (window.AudioContext || window.webkitAudioContext)();
    const source   = audioCtx.createMediaStreamSource(stream);
    analyserNode   = audioCtx.createAnalyser();
    analyserNode.fftSize = 2048;
    source.connect(analyserNode);

    // Prefer webm/opus for broad browser support
    const mimeType = MediaRecorder.isTypeSupported('audio/webm;codecs=opus')
      ? 'audio/webm;codecs=opus'
      : MediaRecorder.isTypeSupported('audio/webm')
        ? 'audio/webm'
        : '';

    mediaRecorder = new MediaRecorder(stream, mimeType ? { mimeType } : {});
    audioChunks   = [];

    mediaRecorder.ondataavailable = e => {
      if (e.data.size > 0) audioChunks.push(e.data);
    };

    mediaRecorder.onstop = () => {
      stream.getTracks().forEach(t => t.stop());
      stopWaveform();
      stopTimer();

      const blob = new Blob(audioChunks, { type: mediaRecorder.mimeType || 'audio/webm' });
      const url  = URL.createObjectURL(blob);

      // Show playback
      const playback = document.getElementById('audioPlayback');
      if (playback) {
        playback.src = url;
        document.getElementById('playbackArea').classList.remove('hidden');
      }

      // Inject blob as a File into a new file input so the form can submit it
      injectAudioBlob(blob);
    };

    mediaRecorder.start(100); // collect in 100ms chunks
    drawWaveform(analyserNode);
    startTimer();

    document.getElementById('startBtn').disabled = true;
    document.getElementById('stopBtn').disabled  = false;
    document.getElementById('recorderArea').classList.add('recording');
  } catch (err) {
    if (err.name === 'NotAllowedError') {
      alert('Microphone access denied. Please allow microphone access in your browser settings.');
    } else {
      alert('Error starting recording: ' + err.message);
    }
  }
}

function stopRecording() {
  if (mediaRecorder && mediaRecorder.state !== 'inactive') {
    mediaRecorder.stop();
  }
  document.getElementById('startBtn').disabled = false;
  document.getElementById('stopBtn').disabled  = true;
  document.getElementById('recorderArea').classList.remove('recording');
}

function discardRecording() {
  // Revoke the object URL to free memory
  const playback = document.getElementById('audioPlayback');
  if (playback && playback.src) {
    URL.revokeObjectURL(playback.src);
    playback.src = '';
  }

  // Remove the injected file input so no stale blob is submitted
  const fi = document.getElementById('recordedFileInput');
  if (fi) fi.remove();

  // Hide playback area
  document.getElementById('playbackArea').classList.add('hidden');

  // Reset timer
  secondsElapsed = 0;
  const timerEl = document.getElementById('timer');
  if (timerEl) timerEl.textContent = '00:00';

  // Reset chunk storage
  audioChunks = [];
  recordedBlob = null;
  mediaRecorder = null;

  // Draw idle waveform
  stopWaveform();

  // Re-enable start button
  document.getElementById('startBtn').disabled = false;
  document.getElementById('stopBtn').disabled  = true;
}

// Stores the recorded blob for use during form submission
let recordedBlob = null;

function injectAudioBlob(blob) {
  recordedBlob = blob;
}

// ── Upload tab helpers ─────────────────────────────────────────────────────────
function previewFile(input) {
  const file    = input.files[0];
  const preview = document.getElementById('filePreview');
  if (!file || !preview) return;

  const sizeMB = (file.size / 1024 / 1024).toFixed(2);
  preview.innerHTML = `
    <div class="file-info">
      <span class="file-name">📄 ${file.name}</span>
      <span class="file-size">${sizeMB} MB</span>
    </div>
  `;
  preview.classList.remove('hidden');
  document.getElementById('uploadArea').classList.add('has-file');
}

function handleDrop(e) {
  e.preventDefault();
  document.getElementById('uploadArea').classList.remove('dragover');
  const file = e.dataTransfer.files[0];
  if (!file) return;

  const input = document.getElementById('audio_file');
  const dt    = new DataTransfer();
  dt.items.add(file);
  input.files = dt.files;
  previewFile(input);
}

// ── Form submit feedback ───────────────────────────────────────────────────────
document.addEventListener('DOMContentLoaded', () => {
  const form = document.getElementById('submitForm');
  if (!form) return;

  form.addEventListener('submit', async e => {
    e.preventDefault();

    const uploadFile = document.getElementById('audio_file')?.files[0];

    // Validation
    if (currentMode === 'upload' && !uploadFile) {
      alert('Please select or drag an audio file to upload.');
      return;
    }
    if (currentMode === 'record' && !recordedBlob) {
      alert('Please record audio first before submitting.');
      return;
    }

    // Show loading state
    const btn = document.getElementById('submitBtn');
    if (btn) {
      btn.querySelector('.btn-text').textContent = 'Uploading…';
      btn.querySelector('.btn-spinner').classList.remove('hidden');
      btn.disabled = true;
    }

    // Build FormData manually so the blob is always sent correctly
    const fd = new FormData();
    fd.append('name',  document.getElementById('name')?.value  || '');
    fd.append('phone', document.getElementById('phone')?.value || '');

    if (currentMode === 'record' && recordedBlob) {
      const ext  = recordedBlob.type.includes('ogg') ? 'ogg' : 'webm';
      fd.append('audio_file', recordedBlob, `recording.${ext}`);
    } else if (uploadFile) {
      fd.append('audio_file', uploadFile, uploadFile.name);
    }

    try {
      const resp = await fetch('/submit', { method: 'POST', body: fd });
      if (resp.redirected) {
        window.location.href = resp.url;
      } else if (resp.ok) {
        window.location.href = '/submissions';
      } else {
        const msg = await resp.text();
        alert('Submission failed: ' + msg);
        if (btn) {
          btn.querySelector('.btn-text').textContent = 'Submit Recording';
          btn.querySelector('.btn-spinner').classList.add('hidden');
          btn.disabled = false;
        }
      }
    } catch (err) {
      alert('Network error: ' + err.message);
      if (btn) {
        btn.querySelector('.btn-text').textContent = 'Submit Recording';
        btn.querySelector('.btn-spinner').classList.add('hidden');
        btn.disabled = false;
      }
    }
  });

  // Draw idle waveform on load
  stopWaveform();
});
