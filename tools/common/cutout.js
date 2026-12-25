// Background removal shared by /tools/*. Runs in a module worker (this same file), because without
// WebGPU one photo keeps the CPU busy for a minute or so. Weights and code are all MIT / Apache-2.0.

const TF_URL = 'https://cdn.jsdelivr.net/npm/@huggingface/transformers@4.3.1/dist/transformers.min.js'; // Apache-2.0
const MODEL = 'sohak-gg/clearcut-birefnet-lite-mobile'; // BiRefNet_lite (MIT, Peng Zheng et al.), low-memory ONNX export (80 MB)
const MODEL_REV = '270ffa5d4778bb9e51a172d224bd8c86e73e1662';
const MODEL_FILE = 'birefnet_lite_mobile';
const COPY_HOST = new URL('/models/', import.meta.url).href; // our copy (repo Hwemo-Chung/models), used if the original is gone
const SIDE = 1024; // the model only accepts 1024 x 1024; the mask is stretched back to the photo
const GPU_BUFFER = 256 * 2 ** 20; // largest buffer the model binds on WebGPU

// ---------- page side ----------
let worker = null, lastId = 0;
const jobs = new Map();

// Returns a PNG Blob of the photo at its own size with the background made transparent.
// onProgress(loaded, total) reports model download bytes; onProgress(null) means the photo is being processed.
export function removeBackground(blob, onProgress = () => {}) {
  worker ??= startWorker();
  return new Promise((resolve, reject) => {
    jobs.set(++lastId, { resolve, reject, onProgress });
    worker.postMessage({ id: lastId, blob });
  });
}

function startWorker() {
  const w = new Worker(import.meta.url, { type: 'module' });
  w.onmessage = ({ data: { id, type, value } }) => {
    const job = jobs.get(id);
    if (type === 'progress') return job.onProgress(...value);
    jobs.delete(id);
    if (type === 'done') job.resolve(value); else job.reject(new Error(value));
  };
  w.onerror = (e) => {
    w.terminate();
    worker = null;
    for (const job of jobs.values()) job.reject(new Error(e.message || 'worker failed'));
    jobs.clear();
  };
  return w;
}

// ---------- worker side ----------
let modelP = null, useGpu = true;

function loadModel(report) {
  modelP ??= (async () => {
    const T = await import(TF_URL);
    if (useGpu) useGpu = await gpuFits();
    const original = `https://huggingface.co/${MODEL}/resolve/${MODEL_REV}/${MODEL_FILE}.onnx`;
    if (!await fetch(original, { method: 'HEAD' }).then((r) => r.ok, () => false)) {
      T.env.remoteHost = COPY_HOST;
      T.env.remotePathTemplate = 'birefnet-lite-mobile/';
    }
    const model = await T.AutoModel.from_pretrained(MODEL, {
      revision: MODEL_REV, subfolder: '', model_file_name: MODEL_FILE, config: { model_type: 'custom' },
      dtype: 'fp32', device: useGpu ? 'webgpu' : 'wasm', // fp32 = no file name suffix; the weights are stored as int8/fp16
      // Without these the WASM heap grows from about 0.9 GB to 1.3 GB, too much for many phones.
      session_options: {
        enableCpuMemArena: false, enableMemPattern: false,
        extra: { optimization: { disable_specified_optimizers: 'ConstantFolding' } },
      },
      progress_callback: (p) => { if (p.status === 'progress' && p.total) report(p.loaded, p.total); },
    });
    return { T, model };
  })().catch((e) => { modelP = null; throw e; });
  return modelP;
}

async function gpuFits() {
  const limits = (await navigator.gpu?.requestAdapter().catch(() => null))?.limits;
  return !!limits && limits.maxStorageBufferBindingSize >= GPU_BUFFER && limits.maxBufferSize >= GPU_BUFFER;
}

async function predict(input, report) {
  const { T, model } = await loadModel(report);
  report(null);
  const { output_image } = await model({ input_image: new T.Tensor('float32', input, [1, 3, SIDE, SIDE]) });
  return output_image.data; // foreground probability, sigmoid already applied
}

async function cutout(blob, report) {
  const photo = await createImageBitmap(blob);
  const small = new OffscreenCanvas(SIDE, SIDE);
  const sx = small.getContext('2d', { willReadFrequently: true });
  sx.fillStyle = '#fff';
  sx.fillRect(0, 0, SIDE, SIDE);
  sx.imageSmoothingQuality = 'high';
  sx.drawImage(photo, 0, 0, SIDE, SIDE);
  const px = sx.getImageData(0, 0, SIDE, SIDE), n = SIDE * SIDE;
  const input = new Float32Array(3 * n), mean = [0.485, 0.456, 0.406], std = [0.229, 0.224, 0.225];
  for (let i = 0; i < n; i++) for (let ch = 0; ch < 3; ch++) input[ch * n + i] = (px.data[i * 4 + ch] / 255 - mean[ch]) / std[ch];

  let alpha;
  try {
    alpha = await predict(input, report);
  } catch (e) {
    if (!useGpu) throw e;
    console.warn(e);
    useGpu = false;
    modelP = null;
    alpha = await predict(input, report);
  }

  for (let i = 0; i < n; i++) px.data[i * 4 + 3] = Math.round(alpha[i] * 255);
  sx.putImageData(px, 0, 0);
  const out = new OffscreenCanvas(photo.width, photo.height);
  const cx = out.getContext('2d');
  cx.drawImage(photo, 0, 0);
  cx.globalCompositeOperation = 'destination-in';
  cx.imageSmoothingQuality = 'high';
  cx.drawImage(small, 0, 0, photo.width, photo.height);
  photo.close();
  return out.convertToBlob({ type: 'image/png' });
}

if (typeof WorkerGlobalScope !== 'undefined' && self instanceof WorkerGlobalScope) {
  let queue = Promise.resolve();
  self.onmessage = ({ data: { id, blob } }) => {
    const send = (type, value) => self.postMessage({ id, type, value });
    queue = queue.then(() => cutout(blob, (...v) => send('progress', v)))
      .then((png) => send('done', png), (e) => { console.error(e); send('error', String(e?.message || e)); });
  };
}
