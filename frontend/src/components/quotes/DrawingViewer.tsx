"use client";

import { Dialog } from "@base-ui/react/dialog";
import Image from "next/image";
import { useEffect, useState } from "react";

import { Button, buttonVariants } from "@/components/ui/button";
import { apiBlob } from "@/lib/api";
import type { DrawingDocument, DrawingOcrSource } from "@/lib/types";

function DrawingImage({ drawing, token, marks }: {
  drawing: DrawingDocument;
  token: string;
  marks: DrawingOcrSource[];
}) {
  const [source, setSource] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [actualSize, setActualSize] = useState(false);

  useEffect(() => {
    const controller = new AbortController();
    let objectUrl: string | undefined;
    apiBlob(`/drawings/${drawing.id}/content`, token, controller.signal)
      .then((blob) => {
        if (controller.signal.aborted) return;
        objectUrl = URL.createObjectURL(blob);
        setSource(objectUrl);
      })
      .catch((err: unknown) => {
        if (!controller.signal.aborted) {
          setError(err instanceof Error ? err.message : "Не удалось открыть чертёж.");
        }
      });
    return () => {
      controller.abort();
      if (objectUrl) URL.revokeObjectURL(objectUrl);
    };
  }, [drawing.id, token]);

  if (error) return <p role="alert" className="p-4 text-sm text-red-700">{error}</p>;
  if (!source) return <p role="status" className="p-4 text-sm text-zinc-600">Загрузка чертежа…</p>;

  return (
    <>
      <div className="flex flex-wrap items-center gap-2 border-b px-4 py-2">
        <Button size="sm" variant="outline" onClick={() => setActualSize((value) => !value)}>
          {actualSize ? "По ширине" : "Исходный размер"}
        </Button>
        <a href={source} download={drawing.filename} className={buttonVariants({ size: "sm", variant: "outline" })}>
          Скачать оригинал
        </a>
      </div>
      <div className="min-h-0 overflow-auto bg-zinc-100 p-3 sm:p-5">
        <div className={actualSize ? "relative w-max" : "relative mx-auto w-fit max-w-full"}>
          <Image
            src={source}
            alt={drawing.filename}
            width={drawing.width}
            height={drawing.height}
            unoptimized
            className={actualSize ? "block h-auto w-auto max-w-none" : "block h-auto w-auto max-w-full"}
            onError={() => setError("Браузер не смог показать чертёж.")}
          />
          {marks.map(({ box, text }, index) => (
            <div key={`${index}-${text}`} data-drawing-annotation=""
              aria-hidden="true" title={text}
              className="absolute border-2 border-blue-600 bg-blue-400/15"
              style={{
                left: `${box.left * 100}%`,
                top: `${box.top * 100}%`,
                width: `${(box.right - box.left) * 100}%`,
                height: `${(box.bottom - box.top) * 100}%`,
              }}
            />
          ))}
        </div>
      </div>
    </>
  );
}

export function DrawingViewer({ drawing, token, marks, triggerLabel = "Открыть чертёж" }: {
  drawing: DrawingDocument;
  token: string;
  marks?: DrawingOcrSource[];
  triggerLabel?: string;
}) {
  const [open, setOpen] = useState(false);
  const annotations = marks ?? drawing.confirmed_requirements?.zones
    .flatMap((zone) => zone.source ? [zone.source] : []) ?? [];
  return (
    <Dialog.Root open={open} onOpenChange={setOpen}>
      <Dialog.Trigger render={<Button type="button" size="sm" variant="outline" />}>
        {triggerLabel}
      </Dialog.Trigger>
      <Dialog.Portal>
        <Dialog.Backdrop className="fixed inset-0 z-40 bg-zinc-950/60" />
        <Dialog.Popup className="fixed inset-0 z-50 m-auto flex h-fit max-h-[calc(100dvh-2rem)] w-[calc(100%-2rem)] max-w-6xl flex-col overflow-hidden rounded-lg border bg-white shadow-xl outline-none">
          <div className="flex items-start justify-between gap-3 border-b px-4 py-3">
            <div className="min-w-0">
              <Dialog.Title className="break-all text-sm font-semibold">{drawing.filename}</Dialog.Title>
              <Dialog.Description className="text-xs text-zinc-600">{drawing.width} × {drawing.height} пикселей</Dialog.Description>
            </div>
            <Dialog.Close render={<Button size="sm" variant="outline" />}>Закрыть</Dialog.Close>
          </div>
          {open && <DrawingImage key={drawing.id} drawing={drawing} token={token} marks={annotations} />}
        </Dialog.Popup>
      </Dialog.Portal>
    </Dialog.Root>
  );
}
