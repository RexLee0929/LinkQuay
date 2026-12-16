from pathlib import Path

root = Path(__file__).resolve().parent
source = ('#!/usr/bin/python3 -I\n' + (root / 'registrar.py').read_text(encoding='utf-8')
          + "\n\nif __name__ == '__main__':\n    raise SystemExit(main())\n")
compile(source, 'cmd/main', 'exec')
(root / 'cmd/main').write_bytes(source.encode('utf-8'))
