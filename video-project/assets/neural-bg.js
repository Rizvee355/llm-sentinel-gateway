(function () {
  "use strict";

  const W = 1920;
  const H = 1080;

  function mulberry32(seed) {
    let a = seed >>> 0;
    return function () {
      a |= 0;
      a = (a + 0x6d2b79f5) | 0;
      let t = Math.imul(a ^ (a >>> 15), 1 | a);
      t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t;
      return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
    };
  }

  function clamp(v, lo, hi) {
    return v < lo ? lo : v > hi ? hi : v;
  }

  function smoothstep(edge0, edge1, x) {
    const t = clamp((x - edge0) / (edge1 - edge0), 0, 1);
    return t * t * (3 - 2 * t);
  }

  function lerp(a, b, t) {
    return a + (b - a) * t;
  }

  // Smooth wave phase integral: steady gentle flow 0..59.5s, smoothly settles to calm stillness by 66.5s
  function wavePhase(globalT) {
    const baseSpeed = 0.25;
    if (globalT <= 59.5) {
      return globalT * baseSpeed;
    }
    const dt = globalT - 59.5;
    const settleLen = 7.0;
    const u = clamp(dt / settleLen, 0, 1);
    const integral = u - u * u * u + 0.5 * u * u * u * u;
    return 59.5 * baseSpeed + integral * settleLen * baseSpeed;
  }

  const rng = mulberry32(20260911);
  const FAR_NODES = [];
  for (let i = 0; i < 36; i++) {
    FAR_NODES.push({
      x: rng() * (W + 240) - 120,
      y: rng() * (H + 160) - 80,
      z: 0.3 + rng() * 0.7,
      isWine: i % 5 === 0,
      phase: rng() * Math.PI * 2,
      radius: i % 5 === 0 ? 2.1 : 1.35,
    });
  }

  const FAR_LINKS = [];
  for (let i = 0; i < FAR_NODES.length; i++) {
    for (let j = i + 1; j < FAR_NODES.length; j++) {
      const dx = FAR_NODES[i].x - FAR_NODES[j].x;
      const dy = FAR_NODES[i].y - FAR_NODES[j].y;
      const d = Math.hypot(dx, dy);
      if (d < 290 && FAR_LINKS.length < 44) {
        FAR_LINKS.push({
          a: i,
          b: j,
          wine: FAR_NODES[i].isWine && FAR_NODES[j].isWine,
          alpha: clamp(1 - d / 290, 0.15, 0.85),
        });
      }
    }
  }

  const RIBBON_COUNT = 9;
  const COLS = 11;
  const WINE_RIBBONS = new Set([2, 5, 7]);
  const COL_XS = [];
  for (let c = 0; c < COLS; c++) {
    COL_XS.push(-100 + (c / (COLS - 1)) * (W + 240));
  }

  const COUNTER_RIBBONS = 5;
  const COUNTER_COLS = 7;

  function primaryPoint(cIdx, rIdx, phase, camShiftX, camShiftY) {
    const xBase = COL_XS[cIdx];
    const xn = cIdx / (COLS - 1);
    const rn = rIdx / (RIBBON_COUNT - 1);

    const sweepY =
      H * 0.74 -
      xn * H * 0.56 +
      Math.sin(xn * Math.PI * 1.15 - 0.35) * 76 +
      Math.cos(xn * Math.PI * 0.75 + 0.4) * 28;

    const spread = (118 + xn * 148) * (rn - 0.5);
    const wave1 = Math.sin(xn * 5.2 - phase * 1.15 + rn * 2.1) * (16 + rn * 10);
    const wave2 = Math.cos(xn * 2.8 + phase * 0.72 - rn * 1.6) * 9;

    const parallax = 0.55 + rn * 0.45;
    return {
      x: xBase + camShiftX * parallax,
      y: sweepY + spread + wave1 + wave2 + camShiftY * parallax,
    };
  }

  function counterPoint(cIdx, rIdx, phase, camShiftX, camShiftY) {
    const xn = cIdx / (COUNTER_COLS - 1);
    const rn = rIdx / (COUNTER_RIBBONS - 1);
    const x = 660 + xn * 1380 + camShiftX * 0.28;
    const baseY = 895 - Math.sin(xn * Math.PI * 0.85) * 84 + (xn - 0.5) * 42;
    const spread = (64 + xn * 40) * (rn - 0.5);
    const undul = Math.sin(xn * 4.0 + phase * 0.85 + rn * 1.8) * 11;
    return {
      x,
      y: baseY + spread + undul + camShiftY * 0.28,
    };
  }

  function drawSmoothCurve(ctx, pts) {
    if (pts.length < 2) return;
    ctx.beginPath();
    ctx.moveTo(pts[0].x, pts[0].y);
    for (let i = 0; i < pts.length - 1; i++) {
      const p0 = pts[Math.max(0, i - 1)];
      const p1 = pts[i];
      const p2 = pts[i + 1];
      const p3 = pts[Math.min(pts.length - 1, i + 2)];
      const cp1x = p1.x + (p2.x - p0.x) / 6;
      const cp1y = p1.y + (p2.y - p0.y) / 6;
      const cp2x = p2.x - (p3.x - p1.x) / 6;
      const cp2y = p2.y - (p3.y - p1.y) / 6;
      ctx.bezierCurveTo(cp1x, cp1y, cp2x, cp2y, p2.x, p2.y);
    }
    ctx.stroke();
  }

  function samplePolyline(pts, u) {
    const clamped = clamp(u, 0, 0.9999);
    const seg = clamped * (pts.length - 1);
    const idx = Math.floor(seg);
    const f = seg - idx;
    const a = pts[idx];
    const b = pts[Math.min(pts.length - 1, idx + 1)];
    return {
      x: lerp(a.x, b.x, f),
      y: lerp(a.y, b.y, f),
    };
  }

  function drawNeuralBackground(ctx, globalT, options) {
    const opts = options || {};
    const bloomX = opts.bloomX !== undefined ? opts.bloomX : W * 0.5;
    const bloomY = opts.bloomY !== undefined ? opts.bloomY : H * 0.5;
    const bloomStrength = opts.bloomStrength !== undefined ? opts.bloomStrength : 0.16;
    const waveOpacityScale = opts.waveOpacity !== undefined ? opts.waveOpacity : 1.0;

    // Scene 1 emergence: subtle visible neural fabric on frame 0, blooming smoothly by 3.2s
    const emerge = globalT < 3.4 ? smoothstep(0.0, 3.2, globalT) : 1.0;
    const baseVisibility = 0.34 + 0.66 * emerge;
    const wineEmerge = globalT < 3.6 ? smoothstep(0.35, 3.2, globalT) : 1.0;

    const phase = wavePhase(globalT);
    const camShiftX = Math.sin(phase * 0.24) * 28 - phase * 1.4;
    const camShiftY = Math.cos(phase * 0.19) * 16;

    // 1. Base Obsidian Fill (#0D0D0D -> #101010 -> #161616)
    const bgGrad = ctx.createLinearGradient(0, 0, W, H);
    bgGrad.addColorStop(0, "#0D0D0D");
    bgGrad.addColorStop(0.52, "#101010");
    bgGrad.addColorStop(1, "#161616");
    ctx.fillStyle = bgGrad;
    ctx.fillRect(0, 0, W, H);

    // 2. Controlled Atmospheric Depth Blooms
    const primaryAura = ctx.createRadialGradient(bloomX, bloomY, 10, bloomX, bloomY, 560);
    primaryAura.addColorStop(0, `rgba(155, 0, 0, ${(bloomStrength * (0.4 + 0.6 * wineEmerge)).toFixed(4)})`);
    primaryAura.addColorStop(0.52, `rgba(155, 0, 0, ${(bloomStrength * 0.26 * wineEmerge).toFixed(4)})`);
    primaryAura.addColorStop(1, "rgba(16, 16, 16, 0)");
    ctx.fillStyle = primaryAura;
    ctx.fillRect(0, 0, W, H);

    const secondaryAura = ctx.createRadialGradient(W * 0.82, H * 0.24, 10, W * 0.82, H * 0.24, 480);
    secondaryAura.addColorStop(0, `rgba(57, 57, 57, ${(0.085 * baseVisibility).toFixed(4)})`);
    secondaryAura.addColorStop(1, "rgba(16, 16, 16, 0)");
    ctx.fillStyle = secondaryAura;
    ctx.fillRect(0, 0, W, H);

    // 3. Far-Plane Subtle Dimensional Neural Constellation
    ctx.save();
    ctx.globalAlpha = 0.72 * baseVisibility * waveOpacityScale;
    for (let i = 0; i < FAR_LINKS.length; i++) {
      const lk = FAR_LINKS[i];
      const na = FAR_NODES[lk.a];
      const nb = FAR_NODES[lk.b];
      const ax = na.x + camShiftX * 0.16 * na.z;
      const ay = na.y + camShiftY * 0.16 * na.z + Math.sin(phase * 0.7 + na.phase) * 5;
      const bx = nb.x + camShiftX * 0.16 * nb.z;
      const by = nb.y + camShiftY * 0.16 * nb.z + Math.sin(phase * 0.7 + nb.phase) * 5;
      ctx.beginPath();
      ctx.moveTo(ax, ay);
      ctx.lineTo(bx, by);
      ctx.lineWidth = 0.8;
      ctx.strokeStyle = lk.wine
        ? `rgba(155, 0, 0, ${(0.20 * lk.alpha * wineEmerge).toFixed(3)})`
        : `rgba(78, 78, 78, ${(0.15 * lk.alpha).toFixed(3)})`;
      ctx.stroke();
    }
    for (let i = 0; i < FAR_NODES.length; i++) {
      const n = FAR_NODES[i];
      const nx = n.x + camShiftX * 0.16 * n.z;
      const ny = n.y + camShiftY * 0.16 * n.z + Math.sin(phase * 0.7 + n.phase) * 5;
      ctx.beginPath();
      ctx.arc(nx, ny, n.radius, 0, Math.PI * 2);
      ctx.fillStyle = n.isWine
        ? `rgba(176, 18, 18, ${(0.50 * wineEmerge).toFixed(3)})`
        : "rgba(124, 124, 124, 0.36)";
      ctx.fill();
    }
    ctx.restore();

    // 4. Distant Calm Lower-Right Counter-Wave
    ctx.save();
    ctx.globalAlpha = 0.58 * baseVisibility * waveOpacityScale;
    const counterGrid = [];
    for (let r = 0; r < COUNTER_RIBBONS; r++) {
      const row = [];
      for (let c = 0; c < COUNTER_COLS; c++) {
        row.push(counterPoint(c, r, phase, camShiftX, camShiftY));
      }
      counterGrid.push(row);
    }
    for (let c = 1; c < COUNTER_COLS - 1; c++) {
      for (let r = 0; r < COUNTER_RIBBONS - 1; r++) {
        const p1 = counterGrid[r][c];
        const p2 = counterGrid[r + 1][c];
        ctx.beginPath();
        ctx.moveTo(p1.x, p1.y);
        ctx.lineTo(p2.x, p2.y);
        ctx.lineWidth = 0.9;
        ctx.strokeStyle =
          r === 2 && c % 2 === 0
            ? `rgba(155, 0, 0, ${(0.22 * wineEmerge).toFixed(3)})`
            : "rgba(78, 78, 78, 0.16)";
        ctx.stroke();
      }
    }
    for (let r = 0; r < COUNTER_RIBBONS; r++) {
      const isWine = r === 2;
      const grad = ctx.createLinearGradient(660, 0, W, 0);
      if (isWine) {
        grad.addColorStop(0, "rgba(155,0,0,0.06)");
        grad.addColorStop(0.55, `rgba(184,20,20,${(0.46 * wineEmerge).toFixed(3)})`);
        grad.addColorStop(1, "rgba(155,0,0,0.10)");
        ctx.lineWidth = 1.45;
      } else {
        grad.addColorStop(0, "rgba(72,72,72,0.12)");
        grad.addColorStop(0.6, "rgba(96,96,96,0.34)");
        grad.addColorStop(1, "rgba(57,57,57,0.10)");
        ctx.lineWidth = 0.9;
      }
      ctx.strokeStyle = grad;
      drawSmoothCurve(ctx, counterGrid[r]);
    }
    ctx.restore();

    // 5. Primary Perspective Neural Ribbon Mesh
    ctx.save();
    ctx.globalAlpha = baseVisibility * waveOpacityScale;

    const grid = [];
    for (let r = 0; r < RIBBON_COUNT; r++) {
      const row = [];
      for (let c = 0; c < COLS; c++) {
        row.push(primaryPoint(c, r, phase, camShiftX, camShiftY));
      }
      grid.push(row);
    }

    for (let c = 1; c < COLS - 1; c++) {
      const colEmphasis = 0.14 + (c / COLS) * 0.18;
      for (let r = 0; r < RIBBON_COUNT - 1; r++) {
        const p1 = grid[r][c];
        const p2 = grid[r + 1][c];
        const isAccentLink = (c % 2 === 1 && (r === 2 || r === 5)) || (c === 7 && r === 7);
        ctx.beginPath();
        ctx.moveTo(p1.x, p1.y);
        ctx.lineTo(p2.x, p2.y);
        ctx.lineWidth = isAccentLink ? 1.05 : 0.85;
        ctx.strokeStyle = isAccentLink
          ? `rgba(155, 0, 0, ${(colEmphasis * 1.45 * wineEmerge).toFixed(3)})`
          : `rgba(78, 78, 78, ${colEmphasis.toFixed(3)})`;
        ctx.stroke();

        if (r % 2 === 1 && c < COLS - 2) {
          const pDiag = grid[r + 1][c + 1];
          ctx.beginPath();
          ctx.moveTo(p1.x, p1.y);
          ctx.lineTo(pDiag.x, pDiag.y);
          ctx.lineWidth = 0.72;
          ctx.strokeStyle = `rgba(63, 63, 63, ${(colEmphasis * 0.78).toFixed(3)})`;
          ctx.stroke();
        }
      }
    }

    for (let r = 0; r < RIBBON_COUNT; r++) {
      const isWine = WINE_RIBBONS.has(r);
      const grad = ctx.createLinearGradient(0, 0, W, 0);
      if (isWine) {
        const wPeak = (r === 2 ? 0.70 : 0.56) * wineEmerge;
        grad.addColorStop(0.0, `rgba(155, 0, 0, ${(0.20 * wineEmerge).toFixed(3)})`);
        grad.addColorStop(0.32, `rgba(155, 0, 0, ${(0.36 * wineEmerge).toFixed(3)})`);
        grad.addColorStop(0.72, `rgba(184, 20, 20, ${wPeak.toFixed(3)})`);
        grad.addColorStop(0.94, `rgba(155, 0, 0, ${(0.45 * wineEmerge).toFixed(3)})`);
        grad.addColorStop(1.0, "rgba(155, 0, 0, 0.10)");
        ctx.lineWidth = r === 2 ? 1.9 : 1.5;
      } else {
        const gAlpha = 0.28 + (r / RIBBON_COUNT) * 0.24;
        grad.addColorStop(0.0, `rgba(72, 72, 72, ${(gAlpha * 0.76).toFixed(3)})`);
        grad.addColorStop(0.3, `rgba(78, 78, 78, ${(gAlpha * 0.60).toFixed(3)})`);
        grad.addColorStop(0.68, `rgba(98, 98, 98, ${(gAlpha * 1.05).toFixed(3)})`);
        grad.addColorStop(0.92, `rgba(88, 88, 88, ${(gAlpha * 0.92).toFixed(3)})`);
        grad.addColorStop(1.0, "rgba(57, 57, 57, 0.14)");
        ctx.lineWidth = r % 3 === 0 ? 1.25 : 1.0;
      }
      ctx.strokeStyle = grad;
      drawSmoothCurve(ctx, grid[r]);
    }

    for (let c = 1; c < COLS - 1; c++) {
      for (let r = 0; r < RIBBON_COUNT; r++) {
        const pt = grid[r][c];
        const h = (c * 13 + r * 7) % 11;
        if (WINE_RIBBONS.has(r) && (h === 2 || h === 7)) {
          const pulse = 0.86 + 0.14 * Math.sin(phase * 1.8 + c * 0.9 + r);
          ctx.beginPath();
          ctx.arc(pt.x, pt.y, 10.5 * pulse, 0, Math.PI * 2);
          ctx.fillStyle = `rgba(155, 0, 0, ${(0.20 * wineEmerge).toFixed(3)})`;
          ctx.fill();

          ctx.beginPath();
          ctx.arc(pt.x, pt.y, 3.4, 0, Math.PI * 2);
          ctx.fillStyle = `rgba(184, 20, 20, ${(0.95 * wineEmerge).toFixed(3)})`;
          ctx.fill();

          ctx.beginPath();
          ctx.arc(pt.x, pt.y, 1.2, 0, Math.PI * 2);
          ctx.fillStyle = `rgba(240, 200, 200, ${(0.88 * wineEmerge).toFixed(3)})`;
          ctx.fill();
        } else if (WINE_RIBBONS.has(r) && h === 5) {
          ctx.beginPath();
          ctx.arc(pt.x, pt.y, 2.6, 0, Math.PI * 2);
          ctx.fillStyle = `rgba(155, 0, 0, ${(0.86 * wineEmerge).toFixed(3)})`;
          ctx.fill();
        } else if (h === 1 || h === 4 || h === 8) {
          ctx.beginPath();
          ctx.arc(pt.x, pt.y, h === 4 ? 2.4 : 1.7, 0, Math.PI * 2);
          ctx.fillStyle = h === 4 ? "rgba(128, 128, 128, 0.56)" : "rgba(118, 118, 118, 0.36)";
          ctx.fill();
        }
      }
    }

    const impulseAlpha = globalT > 60 ? 1 - smoothstep(60.5, 65.5, globalT) : 1;
    if (impulseAlpha > 0.01 && wineEmerge > 0.2) {
      const activeRibbons = [2, 5, 7];
      for (let i = 0; i < activeRibbons.length; i++) {
        const r = activeRibbons[i];
        const row = grid[r];
        const u = ((phase * 0.17 + i * 0.34) % 1.0 + 1.0) % 1.0;
        const head = samplePolyline(row, u);
        const tail = samplePolyline(row, Math.max(0, u - 0.07));
        const cometGrad = ctx.createLinearGradient(tail.x, tail.y, head.x, head.y);
        cometGrad.addColorStop(0, "rgba(155, 0, 0, 0)");
        cometGrad.addColorStop(1, `rgba(218, 52, 52, ${(0.62 * impulseAlpha * wineEmerge).toFixed(3)})`);
        ctx.beginPath();
        ctx.moveTo(tail.x, tail.y);
        ctx.lineTo(head.x, head.y);
        ctx.lineWidth = 2.6;
        ctx.lineCap = "round";
        ctx.strokeStyle = cometGrad;
        ctx.stroke();

        ctx.beginPath();
        ctx.arc(head.x, head.y, 4.0, 0, Math.PI * 2);
        ctx.fillStyle = `rgba(240, 195, 195, ${(0.70 * impulseAlpha * wineEmerge).toFixed(3)})`;
        ctx.fill();
      }
    }
    ctx.restore();

    // 6. Subtle Filmic Vignette
    const vig = ctx.createRadialGradient(W * 0.5, H * 0.5, W * 0.25, W * 0.5, H * 0.5, W * 0.72);
    vig.addColorStop(0, "rgba(16, 16, 16, 0)");
    vig.addColorStop(1, "rgba(8, 8, 8, 0.54)");
    ctx.fillStyle = vig;
    ctx.fillRect(0, 0, W, H);
  }

  window.SentinelBg = {
    bindToTimeline: function (canvas, tl, sceneOffsetSec, sceneDuration, optionsFn) {
      if (!canvas || !tl) return;
      canvas.width = W;
      canvas.height = H;
      const ctx = canvas.getContext("2d");
      const state = { t: 0 };

      function draw(localT) {
        const globalT = sceneOffsetSec + localT;
        const opts = typeof optionsFn === "function" ? optionsFn(localT, globalT) : optionsFn;
        drawNeuralBackground(ctx, globalT, opts);
      }

      tl.fromTo(
        state,
        { t: 0 },
        {
          t: sceneDuration,
          duration: sceneDuration,
          ease: "none",
          onUpdate: function () {
            draw(state.t);
          },
        },
        0
      );
      draw(0);
    },
  };
})();
