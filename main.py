import os
import math
import struct
import argparse
from dataclasses import dataclass
from concurrent.futures import ProcessPoolExecutor, as_completed
from tqdm import tqdm


@dataclass
class BundleTask:
    level: int
    bundle_name: str
    bundle_dir: str
    bundlx_dir: str
    start_x: int  # Bundle 中左上角切片的全局列号
    start_y: int  # Bundle 中左上角切片的全局行号


def lonlat_to_tile(lon_deg: float, lat_deg: float, zoom: int) -> tuple[int, int]:
    """
    将经纬度坐标转换为 Web Mercator 切片坐标 (TMS/Google Maps 风格)。

    :param lon_deg: 经度 (-180 到 180)。
    :param lat_deg: 纬度 (-85.0511 到 85.0511)。
    :param zoom: 缩放级别。
    :return: (xtile, ytile) 坐标元组。
    """
    lat_rad = math.radians(lat_deg)
    n = 2.0 ** zoom
    xtile = int((lon_deg + 180.0) / 360.0 * n)
    ytile = int((1.0 - math.asinh(math.tan(lat_rad)) / math.pi) / 2.0 * n)
    return xtile, ytile


def get_bundle_path(root: str, level: int, r_group: int, c_group: int) -> str:
    """
    构造 bundle 文件的基础路径 (不含扩展名)。

    :param root: 缓存根目录。
    :param level: 缩放级别。
    :param r_group: 行组号 (通常是 Y 坐标)。
    :param c_group: 列组号 (通常是 X 坐标)。
    :return: bundle 文件的路径。
    """
    l_str = f"L{level:02d}"
    r_str = f"R{r_group:04x}"  # 格式化为4位十六进制数
    c_str = f"C{c_group:04x}"  # 格式化为4位十六进制数

    # 使用 os.path.join 确保路径分隔符的正确性
    return os.path.join(root, '_alllayers', l_str, f"{r_str}{c_str}")


# 定义 PNG 和 JPG 的文件签名 (以字节串形式)
# PNG 的签名为 8 字节: 89 50 4E 47 0D 0A 1A 0A
PNG_SIGNATURE = b'\x89PNG\r\n\x1a\n'

# JPG 的签名通常检查前 3 个字节: FF D8 FF
JPG_SIGNATURE = b'\xff\xd8\xff'


def get_image_type_from_bytes(data: bytes) -> str | None:
    """
    根据文件内容的字节来判断图像类型是 'jpg' 还是 'png'。

    :param data: 文件开头的字节数据 (至少需要 8 个字节才能准确判断)。
    :return: 如果是 'jpg' 或 'png'，则返回对应的字符串，否则返回 None。
    """
    if not isinstance(data, bytes) or len(data) < 8:
        # 输入数据不是字节串或长度不足，无法判断
        return None

    # 检查 PNG 签名 (最独特，优先检查)
    # PNG 签名有 8 个字节
    if data.startswith(PNG_SIGNATURE):
        return 'png'

    # 检查 JPG 签名
    # 通常检查前 3 个字节
    if data.startswith(JPG_SIGNATURE):
        return 'jpg'

    # 如果以上都不是，则返回 None
    return 'png'


def find_bundles_for_level(level: int, cache_dir: str, x_min: int, y_min: int, x_max: int, y_max: int) -> list[
    BundleTask]:
    """
    为指定的级别和范围找出所有需要处理的 bundle 文件。

    :param level: 缩放级别。
    :param cache_dir: 缓存根目录。
    :param x_min, y_min, x_max, y_max: 切片坐标范围。
    :return: 一个包含 BundleTask 对象的列表。
    """
    bundle_tasks = []
    pack_size = 128

    # 计算包含所需切片的 bundle 组的边界
    start_c_group = (x_min // pack_size) * pack_size
    end_c_group = (x_max // pack_size) * pack_size
    start_r_group = (y_min // pack_size) * pack_size
    end_r_group = (y_max // pack_size) * pack_size

    # 遍历所有相关的 bundle
    for r_group in range(start_r_group, end_r_group + pack_size, pack_size):
        for c_group in range(start_c_group, end_c_group + pack_size, pack_size):
            bundle_base = get_bundle_path(cache_dir, level, r_group, c_group)
            bundle_file = f"{bundle_base}.bundle"
            bundlx_file = f"{bundle_base}.bundlx"

            # 只有当 bundle 和 bundlx 文件都存在时才添加任务
            if os.path.exists(bundle_file) and os.path.exists(bundlx_file):
                task = BundleTask(
                    level=level,
                    start_x=c_group,
                    start_y=r_group,
                    bundlx_dir=bundlx_file,
                    bundle_dir=bundle_file,
                    bundle_name=os.path.basename(bundle_base)
                )
                bundle_tasks.append(task)
    return bundle_tasks


def process_bundle(task: BundleTask, output_dir: str):
    """
    处理单个 bundle 文件，提取所有切片。这是在子进程中执行的工作函数。

    :param task: 包含 bundle 信息的 BundleTask 对象。
    :param output_dir: 保存提取出的切片的根目录。
    """
    try:
        # 一次性将索引和数据文件读入内存，以提高性能
        with open(task.bundlx_dir, 'rb') as f:
            bundlx_data = f.read()
        with open(task.bundle_dir, 'rb') as f:
            bundle_data = f.read()
    except IOError as e:
        # 如果文件读取失败，则跳过此任务
        # print(f"警告: 无法读取 bundle 文件 {task.bundle_name}: {e}")
        return 0

    tiles_extracted = 0
    pack_size = 128

    for y_offset in range(pack_size):
        for x_offset in range(pack_size):
            # C# 原始代码的索引计算方式: index = 128 * x + y
            # 这对应于列优先（column-major）的存储顺序
            index = pack_size * x_offset + y_offset

            # 从 bundlx 数据中定位并读取 5 字节的偏移量
            # 索引文件有 16 字节的头部，每个索引条目为 5 字节
            index_pos = 16 + 5 * index
            if index_pos + 5 > len(bundlx_data):
                continue  # 防止索引越界

            # **修正**: V1 格式的偏移量是 5 字节 (40位) 小端整数
            offset_bytes = bundlx_data[index_pos: index_pos + 5]
            offset = struct.unpack('<Q', offset_bytes + b'\x00\x00\x00')[0]

            # 偏移量为 0 表示该位置没有切片
            if offset == 0:
                continue

            # 从 bundle 数据中读取切片
            # 首先读取 4 字节的长度信息
            len_bytes = bundle_data[offset: offset + 4]
            tile_length = struct.unpack('<I', len_bytes)[0]

            if tile_length == 0:
                continue

            # 读取实际的切片图像数据
            tile_data = bundle_data[offset + 4: offset + 4 + tile_length]
            image_type = get_image_type_from_bytes(tile_data)

            # 计算切片的全局坐标以用于命名
            tile_x = task.start_x + x_offset
            tile_y = task.start_y + y_offset

            # 按照 ArcGIS 松散格式（exploded format）保存文件
            # L<level>/R<row_hex>/C<col_hex>.png
            level_str = f"L{task.level:02d}"
            row_str = f"R{tile_y:08x}"
            col_str = f"C{tile_x:08x}"

            # 确定输出路径并创建目录
            tile_dir = os.path.join(output_dir, level_str, row_str)
            os.makedirs(tile_dir, exist_ok=True)

            # 保存文件 (假设为 png, 也可以是 jpg 等)
            # tile_path = os.path.join(tile_dir, f"{col_str}.jpg")
            tile_path = os.path.join(tile_dir, f"{col_str}." + image_type)

            with open(tile_path, 'wb') as f_tile:
                f_tile.write(tile_data)

            tiles_extracted += 1

    return tiles_extracted


def main():
    """主执行函数"""
    parser = argparse.ArgumentParser(
        description="从 ArcGIS 紧凑缓存中提取地图切片。",
        formatter_class=argparse.RawTextHelpFormatter
    )
    parser.add_argument("cache_dir", help="ArcGIS 缓存的根目录 (包含 _alllayers 的上一级目录)。")
    parser.add_argument("output_dir", help="保存提取出的切片的输出目录。")
    parser.add_argument("-l", "--levels", required=True, help="要提取的缩放级别范围，格式为 'min-max' (例如 '10-15')。")
    parser.add_argument("-b", "--bbox", required=True,
                        help="地理边界框，格式为 'lon_min,lat_min,lon_max,lat_max' (例如 '116.0,39.5,116.8,40.2')。")
    parser.add_argument("-w", "--workers", type=int, default=os.cpu_count(),
                        help="用于处理的并发进程数 (默认为系统 CPU 核心数)。")

    args = parser.parse_args()

    # --- 解析输入参数 ---
    try:
        lon_min, lat_min, lon_max, lat_max = map(float, args.bbox.split(','))
        level_min, level_max = map(int, args.levels.split('-'))
    except ValueError as e:
        print(f"错误: 无法解析 bbox 或 levels 参数。请检查格式。 ({e})")
        return

    print("开始查找需要处理的 bundle 文件...")
    all_tasks = []
    for level in range(level_min, level_max + 1):
        # 将经纬度范围转换为切片坐标范围
        # 注意：Y 坐标系方向与纬度相反，所以 y_min 对应 lat_max
        x_min, y_min = lonlat_to_tile(lon_min, lat_max, level)
        x_max, y_max = lonlat_to_tile(lon_max, lat_min, level)

        level_tasks = find_bundles_for_level(level, args.cache_dir, x_min, y_min, x_max, y_max)
        print(f"级别 {level}: 发现了 {len(level_tasks)} 个 bundle 文件。")
        all_tasks.extend(level_tasks)

    if not all_tasks:
        print("未找到任何需要处理的 bundle 文件。请检查输入参数是否正确。")
        return

    print(f"\n总共找到 {len(all_tasks)} 个 bundle 文件需要处理。")
    print(f"使用 {args.workers} 个并发进程开始提取...")

    # --- 使用多进程并行处理 ---
    total_tiles_extracted = 0
    with ProcessPoolExecutor(max_workers=args.workers) as executor:
        # 创建 future 列表
        futures = {executor.submit(process_bundle, task, args.output_dir): task for task in all_tasks}

        # 使用 tqdm 显示进度条
        progress_bar = tqdm(as_completed(futures), total=len(all_tasks), unit="bundle", desc="处理进度")
        for future in progress_bar:
            try:
                # 获取子进程的返回结果
                result = future.result()
                total_tiles_extracted += result
            except Exception as e:
                task = futures[future]
                print(f"处理 bundle {task.bundle_name} 时发生错误: {e}")

    print("\n提取完成！")
    print(f"总共提取了 {total_tiles_extracted} 个切片。")
    print(f"文件已保存至: {os.path.abspath(args.output_dir)}")


import shutil
import math


def convert_arcgis_tiles_to_xyz(input_dir, output_dir):
    for level_name in os.listdir(input_dir):
        if not level_name.startswith("L"):
            continue
        z = int(level_name[1:])  # 去掉 'L'
        print(z)
        # if z > 11:
        #     break
        level_path = os.path.join(input_dir, level_name)
        for row_name in os.listdir(level_path):
            if not row_name.startswith("R"):
                continue
            print(row_name[1:])
            y = int(row_name[1:], 16)  # 十六进制转十进制
            # y = math.floor(y / 4)

            row_path = os.path.join(level_path, row_name)

            for file in os.listdir(row_path):
                if not file.startswith("C"):
                    continue
                x = int(file[1:file.rfind('.')], 16)
                # x = math.floor(x / 4)

                ext = os.path.splitext(file)[1]
                src_tile = os.path.join(row_path, file)

                # FileID = (y % 4) + 4 * (x % 4)
                # 生成输出路径
                # out_dir = os.path.join(output_dir, str(z),str(x),str(y))
                out_dir = os.path.join(output_dir, str(z), str(x))

                os.makedirs(out_dir, exist_ok=True)
                dst_tile = os.path.join(out_dir, f"{y}{ext}")

                shutil.copyfile(src_tile, dst_tile)

    print("转换完成 ✅")


if __name__ == "__main__":
    main()
    # convert_arcgis_tiles_to_xyz("/Volumes/My Passport/JS/tiles", "/Users/whs/Downloads/zxy_tiles")
    # print(int('c1', 16)) # 十六进制转十进制

    # convert_arcgis_tiles_to_xyz2()
