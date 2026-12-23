# -*- coding: utf-8 -*-
"""
WAAPI 循环音效扫描工具
=====================
连接 Wwise 扫描指定容器下所有循环音效 (IsLoopingEnabled = True)。

用法:
    python scripts/scan_loop_sounds.py Forest_Ambience          # 扫描指定容器
    python scripts/scan_loop_sounds.py Forest_Ambience City    # 扫描多个容器
    python scripts/scan_loop_sounds.py --all                   # 扫描 Actor-Mixer Hierarchy 全部
    python scripts/scan_loop_sounds.py --help                  # 帮助

可选参数:
    --url ws://127.0.0.1:8080/waapi    # 自定义 WAAPI 地址
    --out result.txt                    # 输出到文件
"""
import argparse
from waapi import WaapiClient

# ---------- 可复用函数 ----------


def connect_wwise(url="ws://127.0.0.1:8080/waapi"):
    """连接 Wwise，返回 WaapiClient"""
    try:
        client = WaapiClient(url=url)
        return client
    except Exception as e:
        print(f"[ERROR] 无法连接 Wwise ({url}): {e}", flush=True)
        return None


def get_descendants(client, obj_id, extra_props=None):
    """获取对象的所有后代，支持自定义返回属性"""
    base_props = ['id', 'name', 'type', 'path']
    if extra_props:
        base_props.extend(extra_props)
    r = client.call('ak.wwise.core.object.get', {
        'from': {'id': [obj_id]},
        'transform': [{'select': ['descendants']}],
        'options': {'return': base_props}
    })
    return r.get('return', []) if r else []


def find_by_search(client, name):
    """通过 search 查找 Wwise 对象"""
    r = client.call('ak.wwise.core.object.get', {
        'from': {'search': [name]},
        'options': {'return': ['id', 'name', 'type', 'path']}
    })
    return r.get('return', []) if r else []


def find_by_path(client, path):
    """通过路径查找 Wwise 对象"""
    r = client.call('ak.wwise.core.object.get', {
        'from': {'path': [path]},
        'options': {'return': ['id', 'name', 'type', 'path']}
    })
    return r.get('return', []) if r else []


def scan_loop_sounds(client, root_id):
    """
    扫描指定根节点下的所有循环音效。
    返回 (all_descendants, loop_sounds, name_has_loop_but_off)
    """
    loop_props = ['@IsLoopingEnabled', '@LoopCount', '@IsLoopingInfinite']
    sound_types = {'Sound', 'RandomSequenceContainer', 'SwitchContainer',
                   'BlendContainer', 'ActorMixer'}

    descs = get_descendants(client, root_id, extra_props=loop_props)

    # 循环音效
    loops = [i for i in descs
             if i.get('@IsLoopingEnabled') in (True, 1)
             and i.get('type') in sound_types]

    # 名字含 loop 但未开启循环
    name_loops = [i for i in descs
                  if 'loop' in i.get('name', '').lower()
                  and i.get('type') in sound_types
                  and i not in loops]

    return descs, loops, name_loops


def format_loop_info(item):
    """格式化循环信息"""
    inf = item.get('@IsLoopingInfinite')
    lc = item.get('@LoopCount', '?')
    return "Infinite" if inf in (True, 1) else f"x{lc}"


def print_scan_result(title, descs, loops, name_loops, out=None):
    """打印扫描结果"""
    def p(*args):
        text = ' '.join(str(a) for a in args)
        print(text, flush=True)
        if out:
            out.write(text + '\n')

    p(f"\n{'='*60}")
    p(f"  {title}")
    p(f"{'='*60}")
    p(f"  Total descendants: {len(descs)}")

    # 类型统计
    tc = {}
    for d in descs:
        t = d.get('type', '?')
        tc[t] = tc.get(t, 0) + 1
    for t, n in sorted(tc.items(), key=lambda x: -x[1]):
        p(f"    {t}: {n}")

    p(f"\n  Looping sounds: {len(loops)}")
    for idx, item in enumerate(loops, 1):
        info = format_loop_info(item)
        p(f"    {idx}. [{item['type']}] {item['name']}  ({info})")
        p(f"       {item.get('path', '')}")

    if name_loops:
        p(f"\n  Name contains 'loop' but NOT looping: {len(name_loops)}")
        for idx, item in enumerate(name_loops, 1):
            p(f"    {idx}. [{item['type']}] {item['name']}  (IsLoopingEnabled={item.get('@IsLoopingEnabled')})")
            p(f"       {item.get('path', '')}")


# ---------- CLI ----------

def main():
    parser = argparse.ArgumentParser(description='扫描 Wwise 中的循环音效')
    parser.add_argument('targets', nargs='*', help='要扫描的 Wwise 容器名称')
    parser.add_argument('--all', action='store_true', help='扫描整个 Actor-Mixer Hierarchy')
    parser.add_argument('--url', default='ws://127.0.0.1:8080/waapi', help='WAAPI 地址')
    parser.add_argument('--out', help='输出文件路径')
    args = parser.parse_args()

    if not args.targets and not args.all:
        parser.print_help()
        return

    out_file = open(args.out, 'w', encoding='utf-8') if args.out else None

    client = connect_wwise(args.url)
    if not client:
        return

    try:
        print(f"Connected to Wwise ({args.url})", flush=True)

        if args.all:
            objs = find_by_path(client, '\\Actor-Mixer Hierarchy')
            if objs:
                descs, loops, name_loops = scan_loop_sounds(client, objs[0]['id'])
                print_scan_result('Actor-Mixer Hierarchy (ALL)', descs, loops, name_loops, out_file)
        else:
            all_loops = []
            for name in args.targets:
                targets = find_by_search(client, name)
                if not targets:
                    print(f"  [WARN] '{name}' not found", flush=True)
                    continue
                target = targets[0]
                descs, loops, name_loops = scan_loop_sounds(client, target['id'])
                print_scan_result(f"{target['name']}  ({target['path']})", descs, loops, name_loops, out_file)
                all_loops.extend(loops)

            if len(args.targets) > 1:
                print(f"\n  TOTAL: {len(all_loops)} looping sounds across {len(args.targets)} targets", flush=True)

    finally:
        client.disconnect()
        print("\nDisconnected", flush=True)
        if out_file:
            out_file.close()
            print(f"Results saved to: {args.out}", flush=True)


if __name__ == '__main__':
    main()
