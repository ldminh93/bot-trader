"use client";

import { useEffect, useState } from "react";

import type { Candle } from "@/lib/types";

interface BinanceKlineTick {
  k?: {
    t: number;
    o: string;
    h: string;
    l: string;
    c: string;
    v: string;
  };
}

const RECONNECT_DELAY_MS = 3000;

/**
 * Merges live OHLCV ticks from Binance's public kline WebSocket stream into
 * the backend-provided candle array, so the chart updates between the
 * backend's ~10s snapshot poll instead of only on it.
 *
 * Only open/high/low/close/volume are ever touched here. ma7/ma25/ma99/delta/
 * cvd are authoritative, indicator-derived values computed server-side — they
 * are deliberately never recomputed client-side. Every closed candle is
 * taken wholesale from each fresh `seedCandles` poll (refreshing those
 * indicator fields); the in-progress last candle keeps its live-ticked
 * OHLCV and only takes the seed's indicator fields, so a slower poll never
 * regresses a price the faster WS stream had already advanced.
 */
export function useLiveKlines(
  symbol: string | null,
  interval: string | null,
  seedCandles: Candle[],
): Candle[] {
  const [candles, setCandles] = useState<Candle[]>(seedCandles);

  useEffect(() => {
    // A fresh seed lands every ~10s backend poll (or WS "snapshot" push),
    // far slower than the Binance kline WS ticks below (sub-second, on
    // every trade). Replacing the still-forming last candle wholesale with
    // the seed would snap its close backward to that poll-time value —
    // visibly *older* than what the live WS had already advanced it to —
    // until the next WS tick ticks it forward again a moment later. That
    // regress-then-advance on every poll is the reported chart price
    // "blink". Only the closed candles before it are safe to take wholesale
    // from the seed (their OHLCV is final); the in-progress last candle
    // keeps its live-ticked OHLCV and only takes the seed's indicator
    // fields (ma7/ma25/etc., which the WS never touches).
    setCandles((current) => {
      if (seedCandles.length === 0) return seedCandles;
      const currentLast = current[current.length - 1];
      const seedLast = seedCandles[seedCandles.length - 1];
      if (currentLast && currentLast.timestamp === seedLast.timestamp) {
        const { open, high, low, close, volume } = currentLast;
        return [...seedCandles.slice(0, -1), { ...seedLast, open, high, low, close, volume }];
      }
      return seedCandles;
    });
  }, [seedCandles]);

  useEffect(() => {
    if (!symbol || !interval) return;
    // Narrowing from the guard above doesn't survive into the nested
    // `connect` function declaration (TS re-widens `symbol`/`interval` to
    // `string | null` there), so capture them as locals once, up front.
    const activeSymbol = symbol;
    const activeInterval = interval;
    let socket: WebSocket | null = null;
    let reconnectTimer: ReturnType<typeof setTimeout> | null = null;
    let stopped = false;

    function connect() {
      const url = `wss://fstream.binance.com/market/ws/${activeSymbol.toLowerCase()}@kline_${activeInterval}`;
      socket = new WebSocket(url);
      socket.onopen = () => {
        if (stopped) return;
        console.info(`[live-klines] connected: ${url}`);
      };
      socket.onerror = () => {
        if (stopped) return;
        console.warn(`[live-klines] connection error: ${url}`);
      };
      socket.onclose = (event) => {
        console.info(`[live-klines] closed (code=${event.code}, reason="${event.reason}"), reconnecting in ${RECONNECT_DELAY_MS}ms`);
        if (!stopped) reconnectTimer = setTimeout(connect, RECONNECT_DELAY_MS);
      };
      socket.onmessage = (event) => {
        // socket.close() doesn't cancel a message already in flight — without
        // this check, a tick for the *previous* symbol that arrives just after
        // cleanup ran could still merge into the now-current symbol's candles,
        // showing another coin's price on the chart.
        if (stopped) return;
        let message: BinanceKlineTick;
        try {
          message = JSON.parse(event.data);
        } catch {
          return;
        }
        const k = message.k;
        if (!k) return;
        const open = Number(k.o);
        const high = Number(k.h);
        const low = Number(k.l);
        const close = Number(k.c);
        const volume = Number(k.v);
        setCandles((current) => {
          if (current.length === 0) return current;
          const last = current[current.length - 1];
          if (k.t === last.timestamp) {
            return [...current.slice(0, -1), { ...last, open, high, low, close, volume }];
          }
          if (k.t > last.timestamp) {
            const appended: Candle = { ...last, timestamp: k.t, open, high, low, close, volume };
            return [...current, appended];
          }
          return current;
        });
      };
    }

    connect();

    return () => {
      stopped = true;
      if (reconnectTimer) clearTimeout(reconnectTimer);
      socket?.close();
    };
  }, [symbol, interval]);

  return candles;
}
