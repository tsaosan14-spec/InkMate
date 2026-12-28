"""纯 Python 零依赖标准 ISO/IEC 18004 QR Code 生成器（Byte 模式 / ECC-L / Version 1~6）。"""

from __future__ import annotations

# Version 1~6 在 ECC-L 下的码字规格：(总数据码字数, 每块纠错码字数, RS 块数)
_VERSION_SPECS: dict[int, tuple[int, int, int]] = {
    1: (19, 7, 1),
    2: (34, 10, 1),
    3: (55, 15, 1),
    4: (80, 20, 1),
    5: (108, 26, 1),
    6: (136, 18, 2),
}

# Version 1~6 的定位对齐图案（Alignment Pattern）坐标列表
_ALIGNMENT_POSITIONS: dict[int, list[int]] = {
    1: [],
    2: [6, 18],
    3: [6, 22],
    4: [6, 26],
    5: [6, 30],
    6: [6, 34],
}

# GF(256) 本原多项式 0x11D (x^8 + x^4 + x^3 + x^2 + 1) 查找表
_GF_EXP = [0] * 512
_GF_LOG = [0] * 256


def _init_gf_tables() -> None:
    """初始化 GF(256) 指数与对数查找表。"""
    x = 1
    for i in range(255):
        _GF_EXP[i] = x
        _GF_LOG[x] = i
        x <<= 1
        if x & 0x100:
            x ^= 0x11D
    for i in range(255, 512):
        _GF_EXP[i] = _GF_EXP[i - 255]


_init_gf_tables()


def _gf_mul(a: int, b: int) -> int:
    """GF(256) 有限域乘法。"""
    if a == 0 or b == 0:
        return 0
    return _GF_EXP[_GF_LOG[a] + _GF_LOG[b]]


def _rs_generator_poly(ec_count: int) -> list[int]:
    """构造度数为 ec_count 的 Reed-Solomon 生成多项式系数（降幂排列）。"""
    poly = [1]
    for i in range(ec_count):
        factor = [1, _GF_EXP[i]]
        next_poly = [0] * (len(poly) + 1)
        for p_idx, p_val in enumerate(poly):
            next_poly[p_idx] ^= _gf_mul(p_val, factor[0])
            next_poly[p_idx + 1] ^= _gf_mul(p_val, factor[1])
        poly = next_poly
    return poly


def _rs_compute_remainder(data: list[int], ec_count: int) -> list[int]:
    """对单个数据块执行多项式长除法，返回 ec_count 个纠错码字。"""
    gen = _rs_generator_poly(ec_count)
    buf = list(data) + [0] * ec_count
    for i in range(len(data)):
        coef = buf[i]
        if coef != 0:
            for j in range(1, len(gen)):
                buf[i + j] ^= _gf_mul(gen[j], coef)
    return buf[len(data) :]


def _select_version(byte_len: int) -> int:
    """根据待编码字节长度选择最小的合规 QR Version（1~6）。"""
    # Byte 模式下需 4bit 模式头 + 8bit 长度头 = 12bit，即占用约 2 字节开销
    for version in range(1, 7):
        total_data_cw, _, _ = _VERSION_SPECS[version]
        # 数据总比特容量需容纳 4 + 8 + byte_len * 8
        if 12 + byte_len * 8 <= total_data_cw * 8:
            return version
    raise ValueError(f"待编码内容过长（{byte_len} 字节），超出 QR Version 1~6（ECC-L 最大 134 字节）容量。")


def _encode_data_codewords(payload: bytes, version: int) -> list[int]:
    """将字节载荷编码为标准 Byte 模式数据码字序列（含终止符与 0xEC/0x11 填充）。"""
    total_data_cw, _, _ = _VERSION_SPECS[version]
    max_bits = total_data_cw * 8

    bits: list[int] = []

    def append_bits(value: int, length: int) -> None:
        for shift in range(length - 1, -1, -1):
            bits.append((value >> shift) & 1)

    # 1. Byte 模式指示符 0100
    append_bits(0b0100, 4)
    # 2. 字符计数字段（Version 1~9 固定 8 bits）
    append_bits(len(payload), 8)
    # 3. 原始 UTF-8 字节流
    for b in payload:
        append_bits(b, 8)
    # 4. 最多 4 位终止符 0
    term_len = min(4, max_bits - len(bits))
    append_bits(0, term_len)
    # 5. 补 0 至字节对齐
    while len(bits) % 8 != 0:
        bits.append(0)

    codewords: list[int] = []
    for i in range(0, len(bits), 8):
        byte_val = 0
        for bit in bits[i : i + 8]:
            byte_val = (byte_val << 1) | bit
        codewords.append(byte_val)

    # 6. 交替使用 0xEC 与 0x11 填充至目标数据码字数
    pad_bytes = (0xEC, 0x11)
    pad_idx = 0
    while len(codewords) < total_data_cw:
        codewords.append(pad_bytes[pad_idx % 2])
        pad_idx += 1
    return codewords


def _build_interleaved_bits(data_codewords: list[int], version: int) -> list[int]:
    """对数据码字分块计算 Reed-Solomon 纠错码并按 ISO/IEC 18004 交织输出比特流。"""
    total_data_cw, ec_per_block, num_blocks = _VERSION_SPECS[version]
    block_data_len = total_data_cw // num_blocks

    data_blocks: list[list[int]] = []
    ec_blocks: list[list[int]] = []
    offset = 0
    for _ in range(num_blocks):
        block = data_codewords[offset : offset + block_data_len]
        offset += block_data_len
        data_blocks.append(block)
        ec_blocks.append(_rs_compute_remainder(block, ec_per_block))

    interleaved: list[int] = []
    for i in range(block_data_len):
        for block in data_blocks:
            interleaved.append(block[i])
    for i in range(ec_per_block):
        for ec in ec_blocks:
            interleaved.append(ec[i])

    out_bits: list[int] = []
    for cw in interleaved:
        for shift in range(7, -1, -1):
            out_bits.append((cw >> shift) & 1)

    # Version 2~6 需补 7 位剩余 0 比特
    remainder_bits = 0 if version == 1 else 7
    out_bits.extend([0] * remainder_bits)
    return out_bits


def _place_function_patterns(version: int) -> tuple[list[list[bool]], list[list[bool]]]:
    """构建带全部功能图案的初始矩阵与功能模块标记表（is_function）。"""
    size = 17 + 4 * version
    modules = [[False] * size for _ in range(size)]
    is_func = [[False] * size for _ in range(size)]

    def set_func(r: int, c: int, dark: bool) -> None:
        if 0 <= r < size and 0 <= c < size:
            modules[r][c] = dark
            is_func[r][c] = True

    # 1. 三个 Finder Pattern（7x7）及 1 格白边 Separator
    finder_origins = [(0, 0), (0, size - 7), (size - 7, 0)]
    for fr, fc in finder_origins:
        for dr in range(-1, 8):
            for dc in range(-1, 8):
                r, c = fr + dr, fc + dc
                if not (0 <= r < size and 0 <= c < size):
                    continue
                if 0 <= dr <= 6 and 0 <= dc <= 6:
                    dist = max(abs(dr - 3), abs(dc - 3))
                    dark = dist in (0, 1, 3)
                else:
                    dark = False
                set_func(r, c, dark)

    # 2. Timing Pattern（第 6 行与第 6 列交替黑白）
    for i in range(8, size - 8):
        dark = (i % 2 == 0)
        set_func(6, i, dark)
        set_func(i, 6, dark)

    # 3. 固定深色模块 Dark Module: (4 * version + 9, 8)
    set_func(4 * version + 9, 8, True)

    # 4. Alignment Pattern（5x5）
    positions = _ALIGNMENT_POSITIONS[version]
    for ar in positions:
        for ac in positions:
            # 跳过与 3 个 Finder 重叠的角位
            if is_func[ar][ac]:
                continue
            for dr in range(-2, 3):
                for dc in range(-2, 3):
                    dark = max(abs(dr), abs(dc)) in (0, 2)
                    set_func(ar + dr, ac + dc, dark)

    # 5. 预留 Format Info 区域（15 bits 两份，掩码确定后再写入真实值）
    for c in (0, 1, 2, 3, 4, 5, 7, 8):
        set_func(8, c, False)
    for r in (0, 1, 2, 3, 4, 5, 7):
        set_func(r, 8, False)
    for r in range(size - 7, size):
        set_func(r, 8, False)
    for c in range(size - 8, size):
        set_func(8, c, False)

    return modules, is_func


def _place_data_bits(
    modules: list[list[bool]],
    is_func: list[list[bool]],
    bits: list[int],
) -> None:
    """按标准右下角起笔的 2 列蛇形路径写入数据与纠错比特。"""
    size = len(modules)
    bit_idx = 0
    total_bits = len(bits)
    upward = True
    col = size - 1

    while col > 0:
        if col == 6:
            # 跳过垂直 Timing Pattern 所在第 6 列
            col -= 1
        rows = range(size - 1, -1, -1) if upward else range(size)
        for row in rows:
            for dc in (0, -1):
                c = col + dc
                if not is_func[row][c]:
                    dark = bool(bits[bit_idx]) if bit_idx < total_bits else False
                    modules[row][c] = dark
                    bit_idx += 1
        upward = not upward
        col -= 2


def _mask_condition(mask_id: int, r: int, c: int) -> bool:
    """ISO/IEC 18004 定义的 8 种标准掩码判定公式。"""
    if mask_id == 0:
        return (r + c) % 2 == 0
    if mask_id == 1:
        return r % 2 == 0
    if mask_id == 2:
        return c % 3 == 0
    if mask_id == 3:
        return (r + c) % 3 == 0
    if mask_id == 4:
        return ((r // 2) + (c // 3)) % 2 == 0
    if mask_id == 5:
        return ((r * c) % 2) + ((r * c) % 3) == 0
    if mask_id == 6:
        return (((r * c) % 2) + ((r * c) % 3)) % 2 == 0
    if mask_id == 7:
        return (((r + c) % 2) + ((r * c) % 3)) % 2 == 0
    raise ValueError(f"非法掩码编号: {mask_id}")


def _compute_format_bits_ecc_l(mask_id: int) -> int:
    """计算 ECC-L（01）与指定 mask_id 对应的 15 位格式信息（含 BCH 校验与 0x5412 异或掩码）。"""
    # ECC-L 格式前缀为 0b01
    fmt_data = (0b01 << 3) | (mask_id & 0b111)
    rem = fmt_data << 10
    for bit in range(14, 9, -1):
        if (rem >> bit) & 1:
            rem ^= 0x537 << (bit - 10)
    return ((fmt_data << 10) | rem) ^ 0x5412


def _write_format_info(matrix: list[list[bool]], mask_id: int) -> None:
    """将 15 位格式信息写入矩阵的两处标准副本位置。"""
    size = len(matrix)
    fmt = _compute_format_bits_ecc_l(mask_id)

    def bit_at(pos: int) -> bool:
        return bool((fmt >> pos) & 1)

    # 副本 1：左上角（MSB bit 14 -> LSB bit 0）
    top_left_cols = [0, 1, 2, 3, 4, 5, 7, 8]
    for idx, c in enumerate(top_left_cols):
        matrix[8][c] = bit_at(14 - idx)
    top_left_rows = [7, 5, 4, 3, 2, 1, 0]
    for idx, r in enumerate(top_left_rows):
        matrix[r][8] = bit_at(6 - idx)

    # 副本 2：左下角（bit 14..8）+ 右上角（bit 7..0）
    for idx in range(7):
        matrix[size - 1 - idx][8] = bit_at(14 - idx)
    for idx in range(8):
        matrix[8][size - 8 + idx] = bit_at(7 - idx)


def _apply_mask(
    base_modules: list[list[bool]],
    is_func: list[list[bool]],
    mask_id: int,
) -> list[list[bool]]:
    """复制基础矩阵，对非功能模块应用指定掩码并写入格式信息。"""
    size = len(base_modules)
    masked = [row[:] for row in base_modules]
    for r in range(size):
        for c in range(size):
            if not is_func[r][c] and _mask_condition(mask_id, r, c):
                masked[r][c] = not masked[r][c]
    _write_format_info(masked, mask_id)
    return masked


def _evaluate_penalty(matrix: list[list[bool]]) -> int:
    """按 ISO/IEC 18004 四项罚分规则计算掩码后矩阵的视觉平衡惩罚分数（越低越优）。"""
    size = len(matrix)
    penalty = 0

    # 规则 1：同行或同列连续 5 个及以上同色模块
    for r in range(size):
        run_color = matrix[r][0]
        run_len = 1
        for c in range(1, size):
            if matrix[r][c] == run_color:
                run_len += 1
            else:
                if run_len >= 5:
                    penalty += 3 + (run_len - 5)
                run_color = matrix[r][c]
                run_len = 1
        if run_len >= 5:
            penalty += 3 + (run_len - 5)

    for c in range(size):
        run_color = matrix[0][c]
        run_len = 1
        for r in range(1, size):
            if matrix[r][c] == run_color:
                run_len += 1
            else:
                if run_len >= 5:
                    penalty += 3 + (run_len - 5)
                run_color = matrix[r][c]
                run_len = 1
        if run_len >= 5:
            penalty += 3 + (run_len - 5)

    # 规则 2：2x2 同色方块
    for r in range(size - 1):
        for c in range(size - 1):
            v = matrix[r][c]
            if v == matrix[r][c + 1] == matrix[r + 1][c] == matrix[r + 1][c + 1]:
                penalty += 3

    # 规则 3：类 Finder 伪图样（1:1:3:1:1 前后带 4 格白边）
    pat_a = (True, False, True, True, True, False, True, False, False, False, False)
    pat_b = (False, False, False, False, True, False, True, True, True, False, True)
    for r in range(size):
        row = matrix[r]
        for c in range(size - 10):
            seg = tuple(row[c : c + 11])
            if seg == pat_a or seg == pat_b:
                penalty += 40
    for c in range(size):
        for r in range(size - 10):
            seg = tuple(matrix[r + k][c] for k in range(11))
            if seg == pat_a or seg == pat_b:
                penalty += 40

    # 规则 4：深浅模块比例偏离 50%
    dark_count = sum(1 for row in matrix for cell in row if cell)
    total = size * size
    ratio_pct = (dark_count * 100) / total
    deviation_steps = int(abs(ratio_pct - 50.0) // 5)
    penalty += deviation_steps * 10
    return penalty


def generate_qr_matrix(data: str) -> list[list[bool]]:
    """将字符串（UTF-8）编码为标准 ISO/IEC 18004 QR Code 布尔矩阵（True 为黑块）。"""
    if not data:
        raise ValueError("QR Code 编码内容不能为空。")
    payload = data.encode("utf-8")
    version = _select_version(len(payload))

    data_cw = _encode_data_codewords(payload, version)
    bits = _build_interleaved_bits(data_cw, version)
    base_modules, is_func = _place_function_patterns(version)
    _place_data_bits(base_modules, is_func, bits)

    best_matrix: list[list[bool]] | None = None
    best_penalty = 10**9
    for mask_id in range(8):
        candidate = _apply_mask(base_modules, is_func, mask_id)
        score = _evaluate_penalty(candidate)
        if score < best_penalty:
            best_penalty = score
            best_matrix = candidate

    assert best_matrix is not None
    return best_matrix


def generate_qr_svg(data: str, module_size: int = 6, border: int = 4) -> str:
    """将字符串渲染为紧凑、清晰、零外链的标准 QR Code SVG 文本。"""
    matrix = generate_qr_matrix(data)
    n = len(matrix)
    scale = max(1, int(module_size))
    pad = max(1, int(border))
    canvas_size = (n + 2 * pad) * scale

    path_parts: list[str] = []
    for r, row in enumerate(matrix):
        y = (r + pad) * scale
        for c, is_dark in enumerate(row):
            if is_dark:
                x = (c + pad) * scale
                path_parts.append(f"M{x} {y}h{scale}v{scale}h-{scale}z")

    path_d = "".join(path_parts)
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" '
        f'viewBox="0 0 {canvas_size} {canvas_size}" '
        f'width="{canvas_size}" height="{canvas_size}" '
        f'role="img" aria-label="手机扫码传图二维码" shape-rendering="crispEdges">'
        f'<rect width="100%" height="100%" fill="#FFFFFF"/>'
        f'<path d="{path_d}" fill="#1E293B"/>'
        f"</svg>"
    )
