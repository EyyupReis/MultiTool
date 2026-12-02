// Thin fetch wrapper for the local MultiTool API. Errors carry Turkish messages.

export class ApiError extends Error {
  constructor(message, status = 0) {
    super(message);
    this.name = 'ApiError';
    this.status = status;
  }
}

const OFFLINE_MESSAGE = 'MultiTool uygulamasına bağlanılamadı. Uygulamanın çalıştığını kontrol et.';

function messageFrom(data, status) {
  if (data && typeof data.detail === 'string') return data.detail;
  if (data && typeof data.error === 'string') return data.error;
  if (data && Array.isArray(data.detail)) return 'Gönderilen değerlerden biri geçersiz.';
  if (status === 404) return 'İstenen kayıt bulunamadı.';
  if (status === 413) return 'Dosya çok büyük.';
  if (status >= 500) return `Uygulamada beklenmeyen bir hata oluştu (${status}).`;
  return `İşlem tamamlanamadı (${status}).`;
}

export async function api(path, { method = 'GET', body, signal } = {}) {
  const init = { method, signal, headers: {} };
  if (body !== undefined) {
    init.headers['Content-Type'] = 'application/json';
    init.body = JSON.stringify(body);
  }
  let response;
  try {
    response = await fetch(path, init);
  } catch (error) {
    if (error?.name === 'AbortError') throw error;
    throw new ApiError(OFFLINE_MESSAGE, 0);
  }
  if (!response.ok) {
    let data = null;
    try { data = await response.json(); } catch { /* not JSON */ }
    throw new ApiError(messageFrom(data, response.status), response.status);
  }
  if (response.status === 204) return null;
  const type = response.headers.get('Content-Type') || '';
  return type.includes('application/json') ? response.json() : null;
}

export const get = (path, options) => api(path, options);
export const post = (path, body, options) => api(path, { ...options, method: 'POST', body: body ?? {} });
export const put = (path, body) => api(path, { method: 'PUT', body });
export const patch = (path, body) => api(path, { method: 'PATCH', body });
export const del = path => api(path, { method: 'DELETE' });

export const enc = encodeURIComponent;

/** Multipart upload with progress (fetch has no upload progress). */
export function upload(path, formData, onProgress) {
  return new Promise((resolve, reject) => {
    const xhr = new XMLHttpRequest();
    xhr.open('POST', path);
    xhr.responseType = 'json';
    xhr.upload.addEventListener('progress', event => {
      if (event.lengthComputable && onProgress) onProgress(event.loaded / event.total);
    });
    xhr.addEventListener('load', () => {
      if (xhr.status >= 200 && xhr.status < 300) resolve(xhr.response);
      else reject(new ApiError(messageFrom(xhr.response, xhr.status), xhr.status));
    });
    xhr.addEventListener('error', () => reject(new ApiError(OFFLINE_MESSAGE, 0)));
    xhr.addEventListener('abort', () => reject(new ApiError('Yükleme iptal edildi.', 0)));
    xhr.send(formData);
  });
}
