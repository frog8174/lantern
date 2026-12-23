/* 石頭。不是一張圖：一顆球切掉幾個平面（鑿面），加上裂縫和粗糙，存成「每一點朝哪裡」。光固定從左上來，滾動時哪一面朝光、哪一面就亮。 */
const Rock = (() => {
  const N = 192, SPAN = 1.02, map = new Float32Array(N * N * 3), high = new Float32Array(N * N), clamp = (v, a, b) => Math.max(a, Math.min(b, v));  // map 每點：朝向 x、y、墨色（0 線～1 石面，−1 在石頭外面）；SPAN：圖的半寬（石頭半徑＝1）
  let seed = 23; const rnd = () => (seed = seed * 16807 % 2147483647) / 2147483647;  // 固定的亂數：每次都是同一顆石頭
  const cuts = [], cracks = [], unit = (i) => ((i + 0.5) / N * 2 - 1) * SPAN;
  for (let i = 0; i < 15; i++) { const z = 1 - (i + 0.5) / 15 * 0.86, a = i * 2.39996 + rnd() * 0.7, s = Math.sqrt(1 - z * z); cuts.push([s * Math.cos(a), s * Math.sin(a), z, 0.87 + rnd() * 0.06]); }
  for (let i = 0; i < 11; i++) { const a = (i + rnd() * 0.6) / 11 * 2 * Math.PI; cuts.push([Math.cos(a), Math.sin(a), 0.1, 0.955 + rnd() * 0.03]); }
  const grid = Array.from({ length: 4096 }, rnd), at = (x, y) => grid[((y & 63) << 6) + (x & 63)], mix = (a, b, t) => a + (b - a) * t * t * (3 - 2 * t);
  const noise = (x, y) => { const X = Math.floor(x), Y = Math.floor(y); return mix(mix(at(X, Y), at(X + 1, Y), x - X), mix(at(X, Y + 1), at(X + 1, Y + 1), x - X), y - Y); };
  const rough = (x, y) => noise(x, y) * 0.55 + noise(x * 2.1 + 9, y * 2.1) * 0.28 + noise(x * 4.3, y * 4.3 + 5) * 0.17;
  /** 裂縫：從邊緣往裡走的折線，會分岔、越走越細。 */
  function crack(x, y, dir, n, w) {
    for (let i = 0; i < n; i++) {
      dir += (rnd() - 0.5) * 1.1; const s = 0.07 + rnd() * 0.07, X = x + s * Math.cos(dir), Y = y + s * Math.sin(dir), end = w * (1 - (i + 1) / n);
      cracks.push([x, y, X, Y, w * (1 - i / n), end]);
      if (n > 4 && i % 3 === 1) crack(X, Y, dir + (rnd() < 0.5 ? -1 : 1) * (0.6 + rnd() * 0.5), 3, end * 0.7);
      x = X; y = Y;
    }
  }
  crack(-0.95, -0.25, 0.35, 9, 0.034); crack(0.42, 0.9, -1.9, 7, 0.028); crack(0.7, -0.72, 2.5, 5, 0.022);
  function toCrack(x, y) {
    let near = 1;
    for (const [a, b, c, d, w, v] of cracks) {
      const X = c - a, Y = d - b, t = clamp(((x - a) * X + (y - b) * Y) / (X * X + Y * Y), 0, 1), e = x - a - t * X, f = y - b - t * Y;
      near = Math.min(near, Math.sqrt(e * e + f * f) - (w + (v - w) * t) / 2);
    }
    return near;
  }
  for (let k = 0; k < N * N; k++) {
    const i = k % N, j = (k - i) / N, bump = (rough(i / 14, j / 14) - 0.5) * 0.09, x = unit(i) + bump / 2, y = unit(j) - bump / 2, r = 1 - x * x - y * y;
    let top = r > 0 ? Math.sqrt(r) : -1, next = 9;  // 最低的那個面就是表面；第二低的離得近＝兩面的交界
    for (const [a, b, c, d] of cuts) { const z = (d - a * x - b * y) / c; if (z < top) { next = top; top = z; } else if (z < next) next = z; }
    high[k] = top < 0 ? -1 : Math.max(0, top + bump * 0.4 + (rough(i / 6, j / 6) - 0.5) * 0.02);
    if (top < 0) { map[k * 3 + 2] = -1; continue; }
    const seam = (0.35 + 0.5 * clamp(rough(i / 18 + 40, j / 18) * 5 - 2, 0, 1)) * (1 - clamp((next - top) / 0.02, 0, 1)), pit = 0.5 * clamp((noise(i / 2.6, j / 2.6 + 30) - 0.86) * 9, 0, 1);
    map[k * 3 + 2] = Math.min(clamp(toCrack(unit(i), unit(j)) / 0.014, 0, 1), 1 - seam, 1 - pit);
  }
  for (let k = 0; k < N * N; k++) if (high[k] >= 0) {
    const h = (q) => high[q] < 0 ? high[k] - 0.06 : high[q], f = N / SPAN / 4, dx = (h(k - 1) - h(k + 1)) * f, dy = (h(k - N) - h(k + N)) * f, l = Math.hypot(dx, dy, 1);
    map[k * 3] = dx / l; map[k * 3 + 1] = dy / l;
  }
  // 輪廓：每個方向到石頭邊緣多遠。平均設成 1，滾一圈走的距離才對
  const RIM = Array.from({ length: 256 }, (_, n) => { const a = n / 128 * Math.PI; let r = 1.02; while (map[(Math.floor((r * Math.sin(a) / SPAN + 1) * N / 2) * N + Math.floor((r * Math.cos(a) / SPAN + 1) * N / 2)) * 3 + 2] < 0 || r >= SPAN) r -= 0.004; return r; });
  const mean = RIM.reduce((a, b) => a + b) / 256, rim = (a) => RIM[Math.round(a / Math.PI * 128) & 255] / mean;  // a：從右邊順時針
  /** 轉了 roll 之後，石頭中心離地多高（最低的一點碰地）。 */
  const tall = (roll) => { let m = 0; for (let n = 0; n < 64; n++) { const a = n / 64 * Math.PI; m = Math.max(m, rim(a - roll) * Math.sin(a)); } return m; };
  const LIGHT = [-0.52, -0.62, 0.59], pad = document.createElement("canvas"), pg = pad.getContext("2d");
  /** 在 g 上以 (x, y) 為中心畫半徑 R、轉了 roll 的石頭。 */
  function draw(g, x, y, R, roll, lamp) {
    const half = R * SPAN / mean, size = Math.max(8, Math.round(2 * half * g.getTransform().a)), S = Math.max(2, Math.ceil(N / size * 1.2)), co = Math.cos(roll), si = Math.sin(roll);  // S：每個畫面點取 S×S 個樣本，邊緣才平順
    pad.width = pad.height = size; const d = pg.createImageData(size, size), p = d.data;
    for (let o = 0; o < p.length; o += 4) {
      const i = o / 4 % size, j = Math.floor(o / 4 / size); let nx = 0, ny = 0, ink = 0, on = 0;
      for (let q = 0; q < S * S; q++) {
        const X = ((i + (q % S + 0.5) / S) / size - 0.5) * N, Y = ((j + (Math.floor(q / S) + 0.5) / S) / size - 0.5) * N, u = Math.floor(X * co + Y * si + N / 2), v = Math.floor(Y * co - X * si + N / 2), m = (v * N + u) * 3;
        if (u < 0 || v < 0 || u >= N || v >= N || map[m + 2] < 0) continue;
        nx += map[m]; ny += map[m + 1]; ink += map[m + 2]; on++;
      }
      if (!on) continue;
      const a = (nx * co - ny * si) / on, b = (nx * si + ny * co) / on, lit = 0.34 + 0.78 * Math.max(0, a * LIGHT[0] + b * LIGHT[1] + Math.sqrt(Math.max(0, 1 - a * a - b * b)) * LIGHT[2]);
      const shine = Math.max(0, lit - 0.92) * 1.6, t = Math.min(1, lit) * (0.25 + 0.75 * ink / on);
      for (let n = 0; n < 3; n++) p[o + n] = (lamp[n] + (255 - lamp[n]) * shine) * (0.14 + 0.86 * t);  // 暗面是石頭自己的顏色壓暗，深淺主題都對
      p[o + 3] = on / S / S * 255;
    }
    pg.putImageData(d, 0, 0); g.drawImage(pad, x - half, y - half, 2 * half, 2 * half);
  }
  return { draw, rim, tall };
})();

/* 薛西弗斯推石頭（燈下模式的進度、所有等待動畫，docs/design.md）。不是播動畫，是從「石頭走了多遠」算出每個關節：
 *   石頭　滾多遠就轉多少（轉角＝距離／半徑），不打滑
 *   腳　　踩下去之後釘在地面同一點，身體從上面過去，再抬腳換下一步
 *   手　　掌心貼著石頭表面的一點，被它往上帶一段，再放開、往下換手；兩手輪流
 *   登頂　站直、轉身、靠著石頭坐下，雙手枕在腦後翹腳（和登入頁休息的那張同一個姿勢）
 * 手肘、膝蓋由兩段骨頭的反向運動學（IK）解出來。往回捲就是同一套動作倒著走。
 * 零件圖 img/sisyphus/puppet.webp；ATLAS、JOINT 的座標都是零件原圖（1344×756）的 px。石頭另外算（Rock）。 */
const Sisyphus = (() => {
  // 零件 → [圖上 x, y, 寬, 高, 原圖左上 x, y]；圖是原圖的 0.32 倍
  const ATLAS = {thigh: [108, 0, 35, 90, 730, 68], shin: [145, 0, 45, 88, 866, 74], torso: [192, 0, 56, 81, 130, 192], uarm: [0, 108, 29, 77, 446, 70], farm: [31, 108, 37, 70, 572, 76], skirt: [70, 108, 62, 65, 130, 422], head: [134, 108, 47, 57, 158, 36], hand: [0, 0, 17, 43, 594, 267.2], palm: [19, 0, 17, 45, 594.3, 267.2], foot: [0, 187, 45, 28, 900, 300]};
  const K = 0.32, k = 0.052, R = 18;  // k：原圖 px → 畫面 px（站直約 46px 高）；R：石頭半徑（直徑到人的胸口）
  const JOINT = { head: [206, 206], torso: [224, 446], skirt: [224, 436], uarm: [491, 113], farm: [630, 110], hand: [630, 272], palm: [630, 272],
                  thigh: [785, 120], shin: [937, 110], foot: [933, 325] };
  // 體格：只加粗、不加長（骨頭長度不變，下面的算法不受影響）；頭略小，身體就顯得更壯。
  // 前臂和小腿要往手腕、腳踝收細，不能整段放大，所以粗細直接畫在圖裡，不在這裡調
  const GIRTH = { torso: 1.3, skirt: 1.16, uarm: 1.42, thigh: 1.32, head: 0.96 };
  const TORSO = [-18 * k, -174 * k], NECK = [-18 * k, -240 * k], NAPE = [-34 * k, -78 * k];  // 髖→肩、髖→頸、頸→後腦
  const UARM = 170 * k, FARM = 162 * k, PALM = 40 * k, THIGH = 192 * k, SHIN = 215 * k, ANKLE = [-94 * k, -53 * k];  // ANKLE：腳尖→腳踝
  const STAND = R + 9;                                   // 站直時離石頭中心多遠；人的座標都以這一點為原點
  const HIP = [STAND - 35.6, -19.5], LEAN = 0.76;        // 推石時的髖部位置、身體前傾
  const STEP = 29, DUTY = 0.62, LAND = 3.5;              // 一個步態循環走多遠、踩地的比例、落腳在髖部前方多遠
  const GRIP = 18, HOLD = 0.65, TH0 = Math.PI + 0.03;    // 換一次手走多遠、貼著石頭的比例、起手角度（π＝石頭正左邊）
  const lerp = (a, b, t) => a + (b - a) * t, mix = (a, b, t) => [lerp(a[0], b[0], t), lerp(a[1], b[1], t)];
  const clamp = (v, a, b) => Math.max(a, Math.min(b, v)), smooth = (t) => t * t * (3 - 2 * t);
  const seg = (t, a, b) => smooth(clamp((t - a) / (b - a), 0, 1));  // 時間 t 在 a～b 秒之間從 0 走到 1
  const rot = ([x, y], a) => [x * Math.cos(a) - y * Math.sin(a), x * Math.sin(a) + y * Math.cos(a)], add = (p, q) => [p[0] + q[0], p[1] + q[1]];

  /** 兩段骨頭 a、b 從 p 伸到 q，回傳中間關節與末端；side 決定往哪邊彎（−1～1，換邊時從中間過）。搆不到就伸直。 */
  function ik(p, q, a, b, side) {
    const dx = q[0] - p[0], dy = q[1] - p[1], d = clamp(Math.hypot(dx, dy), Math.abs(a - b) + 0.01, a + b - 0.01), base = Math.atan2(dy, dx);
    const bend = Math.acos(clamp((a * a + d * d - b * b) / (2 * a * d), -1, 1));
    return [add(p, rot([a, 0], base + side * bend)), add(p, rot([d, 0], base))];
  }
  /** 推石時第 i 隻腳：腳尖離石頭中心多遠、離地多高、腳跟抬起的角度。石頭走到 x。 */
  function foot(x, i) {
    const u = x / STEP + i / 2, n = Math.floor(u), f = u - n, plant = (m) => (m - i / 2) * STEP - STAND + HIP[0] + LAND - x;
    if (f < DUTY) return { dx: plant(n), up: 0, heel: 0.8 * Math.max(0, (f / DUTY - 0.5) / 0.5) ** 1.4, down: true };
    const s = (f - DUTY) / (1 - DUTY);
    return { dx: lerp(plant(n), plant(n + 1), smooth(s)), up: 4 * Math.sin(Math.PI * s), heel: lerp(0.8, -0.12, smooth(s)) * (s < 0.9 ? 1 : (1 - s) * 10), down: false };
  }
  /** 推石時第 j 隻手貼在石頭上的角度；lift＝換手時離開表面多遠。 */
  function hand(x, j) {
    const u = x / GRIP + j / 2, f = u - Math.floor(u), arc = GRIP / R;
    if (f < HOLD) return { th: TH0 - f * arc, lift: 0 };
    const s = (f - HOLD) / (1 - HOLD);
    return { th: TH0 - lerp(HOLD, 0, smooth(s)) * arc, lift: 3 * Math.sin(Math.PI * s) };
  }
  /** 手掌貼在石頭 th 角度上時的手腕與手指方向；cx＝石頭中心在人的座標裡的 x。石頭不圓，要照那一點真正的半徑；1.5＝掌心到手腕中線。 */
  function onStone(th, lift, cx, cy, roll) {
    const n = [Math.cos(th), -Math.sin(th)], t = [Math.sin(th), Math.cos(th)], r = R * Rock.rim(-th - roll) + 1.5 + lift;
    return { wrist: [cx + n[0] * r - t[0] * PALM, cy + n[1] * r - t[1] * PALM], dir: t };
  }

  /** 登頂的時間表（秒）；CHILL 是坐好的時刻，之後只剩翹著的腳在晃，晃到 IDLE 停。 */
  const CHILL = 2.5, IDLE = 11;
  /** 全身姿勢。x＝石頭中心走到哪；t＝登頂後過了幾秒（0＝推石）；gy(x)＝地面高度（往下為正）。
   *  人的座標：原點在 x − STAND 的地面，臉朝右；turn 從 1 到 −1 是轉身，畫的時候左右翻過來。 */
  function pose(x, t, gy) {
    const ax = x - STAND, y0 = gy(ax), turn = Math.cos(Math.PI * seg(t, 0.8, 1.15)), g = (X) => gy(ax + turn * X) - y0;
    const up = seg(t, 0, 0.5), free = seg(t, 0.5, 0.85), sit = seg(t, 1.15, 1.8), chill = seg(t, 1.65, CHILL);
    const roll = x / R, cy = gy(x) - R * Rock.tall(roll) - y0, swing = 4 * Math.PI * x / STEP;
    // 每個姿勢只決定：髖、前傾、頭的角度、兩隻腳踝、兩隻手腕；中間用 blend 接起來，關節最後一次解
    let hip = [HIP[0], HIP[1] + g(HIP[0]) + 0.5 * Math.cos(swing)], lean = LEAN + 0.03 * Math.sin(swing), head = LEAN * 0.55, elbow = [1, 1];
    let legs = [0, 1].map((i) => { const f = foot(x, i), X = f.dx + STAND; return { ...f, ankle: add([X, g(X) - f.up], rot(ANKLE, f.heel)), tilt: f.heel }; });
    let arms = [0, 1].map((j) => { const h = hand(x, j); return { ...h, ...onStone(h.th, h.lift, STAND, cy, roll) }; });
    const blend = (to, w) => {
      if (!w) return;
      hip = mix(hip, to.hip, w); lean = lerp(lean, to.lean, w); head = lerp(head, to.head, w); elbow = elbow.map((v, j) => lerp(v, to.elbow[j], w));
      legs = legs.map((l, i) => ({ ...l, ankle: mix(l.ankle, to.ankle[i], w), tilt: lerp(l.tilt, to.tilt[i], w) }));
      arms = arms.map((a, j) => ({ ...a, wrist: mix(a.wrist, to.wrist[j], w), dir: mix(a.dir, to.dir[j], w) }));
    };
    // 1 站直，一手還扶著石頭 → 2 手放下
    const tall = [0, -21.6], sh = add(tall, rot(TORSO, 0.04)), feet = [add([4, g(4)], ANKLE), add([0.5, g(0.5)], ANKLE)], pat = onStone(2.0, 0, STAND, cy, roll);
    const still = { hip: tall, lean: 0.04, head: 0.04, ankle: feet, tilt: [0, 0], elbow: [1, 1] };
    blend({ ...still, wrist: [pat.wrist, add(sh, [-1.5, 16])], dir: [pat.dir, [0.1, 1]] }, up);
    blend({ ...still, wrist: [add(sh, [1.5, 16]), add(sh, [-1.5, 16])], dir: [[0.1, 1], [0.1, 1]] }, free);
    // 3 轉過身（石頭在背後 −STAND），順著石頭坐下，膝蓋弓起
    const seat = [-2.2, g(-2.2) - 4.2], back = -0.62, far = add([13.5, g(13.5)], ANKLE), s2 = add(seat, rot(TORSO, back));
    blend({ hip: seat, lean: back, head: -0.2, ankle: [add([10, g(10)], ANKLE), far], tilt: [0, 0], elbow: [1, 1], wrist: [add(s2, [7, 9]), add(s2, [8, 8])], dir: [[0.8, 0.6], [0.8, 0.6]] }, sit);
    // 4 翹腳、雙手枕在腦後；坐好後搖兩下頭（yeah, right），腳慢慢晃
    const knee = ik(seat, far, THIGH, SHIN, -1)[0], nape = add(add(seat, rot(NECK, back)), rot(NAPE, -0.12));
    const bob = Math.sin((t - CHILL) * 5.2) * seg(t, CHILL, CHILL + 0.6) * (1 - seg(t, IDLE - 1.2, IDLE)), shake = 0.13 * Math.sin((t - CHILL - 0.2) * 9) * seg(t, CHILL + 0.1, CHILL + 0.3) * (1 - seg(t, CHILL + 1.2, CHILL + 1.6));
    blend({ hip: seat, lean: back, head: -0.12 + shake, ankle: [add(knee, [3.4, -1.6]), far], tilt: [-0.5 + 0.24 * bob, 0], elbow: [-1, 1], wrist: [add(nape, [-0.6, 1]), add(nape, [0.4, 0.6])], dir: [[0.9, -0.35], [0.9, -0.35]] }, chill);

    const neck = add(hip, rot(NECK, lean)), shoulder = add(hip, rot(TORSO, lean));
    return { x, ax, y0, turn, c: [x, cy + y0], roll, hip, lean, head, neck, shoulder, sit, chill,
      legs: legs.map((l) => ({ ...l, knee: ik(hip, l.ankle, THIGH, SHIN, -1)[0] })),
      arms: arms.map((a, j) => { const [e, w] = ik(shoulder, a.wrist, UARM, FARM, elbow[j]); return { ...a, elbow: e, wrist: w }; }) };
  }

  const BASE = { ink: [230, 224, 212], line: [30, 26, 22] };  // 零件圖原本的兩個顏色
  let img = null;
  const skins = new Map();
  /** 依元素目前的主題上色：人＝--ink、線條＝底色（--desk，紙面上由 --sis-line 指定）、石頭＝--lamp。回傳 [近側, 遠側（往底色壓暗）, 石頭的顏色]，同一組顏色只算一次。 */
  function skin(el) {
    const css = getComputedStyle(el), want = ["--ink", css.getPropertyValue("--sis-line") ? "--sis-line" : "--desk", "--lamp"].map((v) => css.getPropertyValue(v).trim()), key = want.join();
    if (skins.has(key)) return skins.get(key);
    const c = document.createElement("canvas"), g = c.getContext("2d", { willReadFrequently: true });
    const [ink, line, lamp] = want.map((v) => { g.clearRect(0, 0, 1, 1); g.fillStyle = v; g.fillRect(0, 0, 1, 1); return g.getImageData(0, 0, 1, 1).data; });
    const pair = [0, 0.42].map((shade) => {
      const o = document.createElement("canvas"); o.width = img.width; o.height = img.height;
      const q = o.getContext("2d"); q.drawImage(img, 0, 0);
      const d = q.getImageData(0, 0, o.width, o.height), p = d.data;
      for (let i = 0; i < p.length; i += 4) {
        const t = clamp((p[i] - BASE.line[0]) / (BASE.ink[0] - BASE.line[0]), 0, 1);  // 這一點是線條（0）還是底色（1）
        for (let n = 0; n < 3; n++) p[i + n] = lerp(lerp(line[n], ink[n], t), line[n], shade);
      }
      q.putImageData(d, 0, 0);
      return o;
    });
    pair.push(lamp);
    skins.set(key, pair);
    return pair;
  }
  const ready = new Promise((ok) => { const im = new Image(); im.onload = () => { img = im; ok(); }; im.src = "img/sisyphus/puppet.webp"; });
  function part(g, src, name, at, angle) {
    const [sx, sy, w, h, ox, oy] = ATLAS[name], [jx, jy] = JOINT[name];
    g.save(); g.translate(at[0], at[1]); g.rotate(angle); g.scale(GIRTH[name] || 1, name === "head" ? GIRTH.head : 1);
    g.drawImage(src, sx, sy, w, h, (ox - jx) * k, (oy - jy) * k, w * k / K, h * k / K);
    g.restore();
  }
  const aim = (p, q) => Math.atan2(p[0] - q[0], q[1] - p[1]);  // 零件原圖都朝下，轉到 p → q 的方向
  function draw(g, P, [near, far, lamp]) {
    g.imageSmoothingQuality = "high";  // 零件縮到約三分之一，預設的取樣會讓線條變雜點
    const man = (f) => { g.save(); g.translate(P.ax, P.y0); g.scale(Math.abs(P.turn) < 0.08 ? 0.08 : P.turn, 1); f(); g.restore(); };
    const leg = (l, src) => { part(g, src, "thigh", P.hip, aim(P.hip, l.knee)); part(g, src, "shin", l.knee, aim(l.knee, l.ankle)); part(g, src, "foot", l.ankle, l.tilt); };
    // 他面向右：近側是右手，看到手背；遠側是左手，看到手心。兩隻的大拇指都朝他自己
    const arm = (a, src) => { part(g, src, src === near ? "hand" : "palm", a.wrist, aim([0, 0], a.dir)); part(g, src, "farm", a.elbow, aim(a.elbow, a.wrist)); part(g, src, "uarm", P.shoulder, aim(P.shoulder, a.elbow)); };
    const head = () => part(g, near, "head", P.neck, P.head), rest = P.chill > 0.5;
    man(() => { leg(P.legs[1], far); if (!rest) arm(P.arms[1], far); });
    Rock.draw(g, ...P.c, R, P.roll, lamp);
    man(() => {
      if (rest) arm(P.arms[1], far);                       // 躺著時兩手都在石頭前面、頭後面
      if (!rest) leg(P.legs[0], near);
      part(g, near, "skirt", P.hip, lerp(P.lean * 0.5, -1.85, P.sit)); part(g, near, "torso", P.hip, P.lean);
      if (rest) { leg(P.legs[0], near); arm(P.arms[0], near); head(); } else { head(); arm(P.arms[0], near); }
    });
  }

  /** 掛到一張 canvas 上。to(x, top)：石頭要走到哪（畫面 px）、是不是山頂。石頭有重量，會慢慢追上去再停。 */
  const W = 124, H = 86, AX = 92, AY = 76;  // canvas 大小；石頭著地點在裡面的位置
  function mount(canvas, gy) {
    const g = canvas.getContext("2d"), calm = matchMedia("(prefers-reduced-motion: reduce)");
    let x = null, v = 0, t = 0, goal = 0, top = false, raf = 0, last = 0, look = null;
    function paint() {
      const dpr = devicePixelRatio || 1;
      if (canvas.width !== Math.round(W * dpr)) { canvas.width = Math.round(W * dpr); canvas.height = Math.round(H * dpr); }
      g.setTransform(dpr, 0, 0, dpr, 0, 0); g.clearRect(0, 0, W, H);
      g.translate(AX - x, AY - gy(x));
      draw(g, pose(x, t, gy), look);
      canvas.style.transform = `translate(${x - AX}px, ${gy(x) - AY}px)`;
    }
    function tick(now) {
      const dt = Math.min(0.033, (now - last) / 1000 || 0.016); last = now;
      if (top || t === 0) { v += ((goal - x) * 49 - v * 14) * dt; x += v * dt; }  // 臨界阻尼：不會衝過頭；要離開山頂得先站起來
      if (top) t = Math.abs(goal - x) < 6 ? Math.min(IDLE, t + dt) : t;
      else t = Math.max(0, Math.min(t, CHILL) - dt * 3);
      const rest = Math.abs(goal - x) < 0.05 && Math.abs(v) < 0.5 && (top ? t === IDLE : t === 0);
      if (rest) { x = goal; v = 0; }
      paint();
      raf = rest ? 0 : requestAnimationFrame(tick);
    }
    return { async to(nx, isTop) {
      goal = nx; top = isTop;
      await ready;
      look = skin(canvas);
      if (x === null || calm.matches) { x = goal; v = 0; t = top ? IDLE : 0; return paint(); }
      if (Math.abs(goal - x) > 260) { x = goal - Math.sign(goal - x) * 90; v = 0; t = 0; }  // 跳很遠（點稜線、跳頁）：直接到附近，走最後一段
      if (!raf) { last = performance.now(); raf = requestAnimationFrame(tick); }
    } };
  }

  /** <sis-push style="--sz:48px">：等待動畫。放進頁面就開始推，拿掉就停。石頭留在畫面裡，地面往後退。 */
  customElements.define("sis-push", class extends HTMLElement {
    connectedCallback() {
      this.setAttribute("aria-hidden", "true");
      const VW = 90, VH = 54, SPEED = 34, gy = (x) => -0.17 * x + 0.4 * Math.sin(x / 9) + 0.2 * Math.sin(x / 3.7);  // 看得到的範圍、每秒走多遠、坡
      const canvas = this.firstChild || this.appendChild(document.createElement("canvas")), g = canvas.getContext("2d");
      const t0 = performance.now(), paint = (now) => {
        if (!this.isConnected) return;
        const z = this.clientHeight * (devicePixelRatio || 1) / VH, x = Math.max(0, now - t0) / 1000 * SPEED;
        if (canvas.height !== Math.round(VH * z)) { canvas.width = Math.round(VW * z); canvas.height = Math.round(VH * z); }
        g.setTransform(z, 0, 0, z, 0, 0); g.clearRect(0, 0, VW, VH); g.translate(62 - x, 44 - gy(x));
        g.strokeStyle = getComputedStyle(this).getPropertyValue("--ink-3"); g.lineWidth = 1; g.beginPath();
        for (let q = x - 64; q <= x + 28; q += 2) g.lineTo(q, gy(q));
        for (let q = Math.floor((x - 64) / 19) * 19; q < x + 28; q += 19) { g.moveTo(q, gy(q)); g.lineTo(q - 2.5, gy(q) + 3.5); g.lineTo(q - 3, gy(q) + 7); }
        g.stroke();
        draw(g, pose(x, 0, gy), skin(this));
        if (!matchMedia("(prefers-reduced-motion: reduce)").matches) requestAnimationFrame(paint);
      };
      ready.then(() => paint(performance.now()));
    }
  });

  // 自我檢查：踩著的腳不滑、貼著的手和石頭表面同速、手和腳都搆得到（不會脫臼）
  for (let x = 0; x < 200; x += 0.5) {
    const a = pose(x, 0, () => 0), b = pose(x + 0.01, 0, () => 0);
    a.legs.forEach((l, i) => {
      if (l.down && b.legs[i].down && l.heel <= b.legs[i].heel) console.assert(Math.abs(l.dx - b.legs[i].dx - 0.01) < 1e-9, "腳打滑", x);
      if (l.down) console.assert(Math.hypot(l.ankle[0] - a.hip[0], l.ankle[1] - a.hip[1]) < THIGH + SHIN + 0.4, "腿不夠長", x);
    });
    a.arms.forEach((h, j) => {
      if (h.lift || b.arms[j].lift || b.arms[j].th >= h.th) return;
      console.assert(Math.abs((h.th - b.arms[j].th) - 0.01 / R) < 1e-9, "手和石頭不同步", x);
      const w = onStone(h.th, 0, STAND, -R * Rock.tall(x / R), x / R).wrist; console.assert(Math.hypot(w[0] - a.shoulder[0], w[1] - a.shoulder[1]) < UARM + FARM + 0.4, "手搆不到", x);
    });
  }
  return { mount, pose, draw, skin, ready, R };
})();
