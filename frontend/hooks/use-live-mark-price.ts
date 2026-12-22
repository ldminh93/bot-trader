"use client";

import { useEffect, useState } from "react";

interface BinanceMarkPriceTick {
  e?: string;
  s?: string;
  p?: string;
  r?: string;
}

export interface LiveMarkPrice {
  symbol: string;
  price: number;
  fundingRate: number;
}

const RECONNECT_DELAY_MS = 3000;

/**
 * Streams Binance Futures mark price (1s cadence) for one symbol straight
 * from the public WebSocket, so the header price and open-position PnL move
 * between the backend's ~10s snapshot poll and the bot's ~20s cycle.
 *
 * Display only: the bot's own decisions and the persisted trade PnL still
 * come from the backend, which overwrites nothing here and is overwritten
 * by nothing here. Returns null until the first tick for the current symbol
 * arrives, so callers fall back to the backend value.
 */
export function useLiveMarkPrice(symbol: string | null): LiveMarkPrice | null {
  const [mark, setMark] = useState<LiveMarkPrice | null>(null);

  useEffect(() => {
    setMark(null);
    if (!symbol) return;
    const activeSymbol = symbol;
    let socket: WebSocket | null = null;
    let reconnectTimer: ReturnType<typeof setTimeout> | null = null;
    let stopped = false;

    function connect() {
      const url = `wss://fstream.binance.com/market/ws/${activeSymbol.toLowerCase()}@markPrice@1s`;
      socket = new WebSocket(url);
      socket.onclose = () => {
        if (!stopped) reconnectTimer = setTimeout(connect, RECONNECT_DELAY_MS);
      };
      socket.onmessage = (event) => {
        // A tick already in flight for the previous symbol can still land
        // after cleanup; never show another coin's price.
        if (stopped) return;
        let message: BinanceMarkPriceTick;
        try {
          message = JSON.parse(event.data);
        } catch {
          return;
        }
        if (message.e !== "markPriceUpdate" || message.s !== activeSymbol) return;
        const price = Number(message.p);
        const fundingRate = Number(message.r);
        if (!Number.isFinite(price) || price <= 0) return;
        setMark({
          symbol: activeSymbol,
          price,
          fundingRate: Number.isFinite(fundingRate) ? fundingRate : 0,
        });
      };
    }

    connect();

    return () => {
      stopped = true;
      if (reconnectTimer) clearTimeout(reconnectTimer);
      socket?.close();
    };
  }, [symbol]);

  return mark?.symbol === symbol ? mark : null;
}
