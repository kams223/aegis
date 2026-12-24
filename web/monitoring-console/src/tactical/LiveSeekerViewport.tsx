import { useEffect, useRef, useState } from 'react';
import type { CameraFrameMetadata } from './models';

function drawFrame(canvas: HTMLCanvasElement, metadata: CameraFrameMetadata, image: HTMLImageElement): void {
  canvas.width = image.naturalWidth;
  canvas.height = image.naturalHeight;
  const context = canvas.getContext('2d');
  if (!context) return;
  context.drawImage(image, 0, 0);

  const width = canvas.width;
  const height = canvas.height;
  const line = Math.max(1, Math.round(Math.max(width, height) / 420));
  const cx = width / 2;
  const cy = height / 2;

  context.strokeStyle = '#3fb950';
  context.lineWidth = line;
  context.beginPath();
  context.moveTo(cx - 18, cy);
  context.lineTo(cx + 18, cy);
  context.moveTo(cx, cy - 18);
  context.lineTo(cx, cy + 18);
  context.stroke();
  context.beginPath();
  context.arc(cx, cy, 13, 0, Math.PI * 2);
  context.stroke();

  context.font = `${Math.max(10, Math.round(height / 36))}px monospace`;
  for (const detection of metadata.detections) {
    const boxWidth = Math.max(4, detection.width_px);
    const boxHeight = Math.max(4, detection.height_px);
    const left = detection.u_px - boxWidth / 2;
    const top = detection.v_px - boxHeight / 2;
    context.strokeStyle = '#f0a657';
    context.lineWidth = line + 1;
    context.strokeRect(left, top, boxWidth, boxHeight);
    context.fillStyle = '#f0a657';
    context.fillText(`${detection.label} ${detection.confidence.toFixed(2)}`, Math.max(2, left), Math.max(12, top - 4));
  }
}

export function LiveSeekerViewport({
  apiBase = '/console/api',
  token,
  droneId,
  pollMs = 250,
}: {
  apiBase?: string;
  token: string;
  droneId: string | null;
  pollMs?: number;
}) {
  const canvasRef = useRef<HTMLCanvasElement>(null);
  const [metadata, setMetadata] = useState<CameraFrameMetadata | null>(null);
  const [status, setStatus] = useState('');

  useEffect(() => {
    if (!token || !droneId) {
      setMetadata(null);
      setStatus('');
      return;
    }

    let cancelled = false;
    const controller = new AbortController();
    const load = async () => {
      try {
        const response = await fetch(
          `${apiBase}/vehicles/${encodeURIComponent(droneId)}/camera/frame?format=json`,
          {
            headers: { Authorization: `Bearer ${token}` },
            signal: controller.signal,
          },
        );
        if (!response.ok) {
          if (!cancelled) {
            setMetadata(null);
            setStatus('');
          }
          return;
        }
        const next = await response.json() as CameraFrameMetadata;
        if (!cancelled) {
          setMetadata(next);
          setStatus('');
        }
      } catch (error) {
        if (cancelled || (error instanceof DOMException && error.name === 'AbortError')) return;
        setMetadata(null);
        setStatus('');
      }
    };

    void load();
    const timer = window.setInterval(() => { void load(); }, pollMs);
    return () => {
      cancelled = true;
      controller.abort();
      window.clearInterval(timer);
    };
  }, [apiBase, droneId, pollMs, token]);

  useEffect(() => {
    if (!metadata || !canvasRef.current) return;
    const canvas = canvasRef.current;
    const image = new Image();
    image.onload = () => {
      if (canvasRef.current === canvas) drawFrame(canvas, metadata, image);
    };
    image.src = `data:image/jpeg;base64,${metadata.image_base64}`;
    return () => { image.onload = null; };
  }, [metadata]);

  return (
    <section className="seeker" aria-label="Live seeker camera">
      <div className="camera-wrap">
        {metadata?.image_base64 ? (
          <canvas ref={canvasRef} aria-label="Live seeker camera with overlays" />
        ) : (
          <div className="camera-empty">No live camera feed</div>
        )}
      </div>
      <p className="camera-status" role="status">
        {metadata
          ? `LIVE seeker · ${metadata.camera.fps.toFixed(1)} fps · ${metadata.detections.length} detection(s)`
          : status}
      </p>
    </section>
  );
}
