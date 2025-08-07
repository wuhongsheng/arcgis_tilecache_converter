# ArcGIS TileCache Converter

一个用于从 ArcGIS 紧凑切片缓存格式（`.bundle` / `.bundlx` 文件）中提取地图瓦片并转换为标准 `z/x/y` 目录结构的 Python 工具。支持 PNG、JPG 图像类型，具备多进程加速能力。

## ✅ 功能特性

- 支持提取 ArcGIS `.bundle` 切片文件
- 自动识别图像格式（PNG / JPG）
- 支持按地理坐标范围提取
- 支持多进程加速（可配置进程数）
- 支持转换为标准 `z/x/y` 格式瓦片结构

## 📦 安装依赖

推荐使用 Python 3.9+ 环境。

```bash
pip install tqdm
```
## 📥 使用方法

```bash
python arcgis_tilecache_converter.py ./ ./tiles --levels "1-18" --bbox "116.7,38.55,118.05,40.25" --workers 64
```
