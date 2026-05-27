#!/usr/bin/env python3
import http.server
import sqlite3
import json
import os
import urllib.parse

DB_PATH = 'soap.db'

def init_db():
    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()
    c.execute('''CREATE TABLE IF NOT EXISTS materials
        (id INTEGER PRIMARY KEY AUTOINCREMENT,
         name TEXT NOT NULL UNIQUE,
         price_fen_per_gram INTEGER NOT NULL,
         stock_grams REAL NOT NULL DEFAULT 0)''')
    c.execute('''CREATE TABLE IF NOT EXISTS recipes
        (id INTEGER PRIMARY KEY AUTOINCREMENT,
         name TEXT NOT NULL UNIQUE,
         instructions TEXT)''')
    c.execute('''CREATE TABLE IF NOT EXISTS recipe_materials
        (id INTEGER PRIMARY KEY AUTOINCREMENT,
         recipe_id INTEGER NOT NULL,
         material_id INTEGER NOT NULL,
         amount_grams REAL NOT NULL,
         FOREIGN KEY(recipe_id) REFERENCES recipes(id),
         FOREIGN KEY(material_id) REFERENCES materials(id))''')
    conn.commit()
    conn.close()

def dict_factory(cursor, row):
    d = {}
    for idx, col in enumerate(cursor.description):
        d[col[0]] = row[idx]
    return d

def get_db():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = dict_factory
    return conn

def fen_to_yuan(fen):
    return round(fen / 100, 2)

def yuan_to_fen(yuan):
    return int(round(yuan * 100))

def mat_with_yuan(mat):
    mat['price_per_gram'] = fen_to_yuan(mat['price_fen_per_gram'])
    del mat['price_fen_per_gram']
    return mat

class Handler(http.server.SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory='.', **kwargs)

    def end_json(self, data, status=200):
        self.send_response(status)
        self.send_header('Content-Type', 'application/json; charset=utf-8')
        self.end_headers()
        self.wfile.write(json.dumps(data, ensure_ascii=False).encode('utf-8'))

    def read_body(self):
        length = int(self.headers.get('Content-Length', 0))
        return json.loads(self.rfile.read(length).decode('utf-8'))

    def do_GET(self):
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path

        if path == '/' or path == '/index.html':
            self.path = '/index.html'
            return super().do_GET()

        if not path.startswith('/api/'):
            return super().do_GET()

        if path == '/api/materials':
            conn = get_db()
            materials = conn.execute('SELECT * FROM materials ORDER BY id').fetchall()
            conn.close()
            return self.end_json([mat_with_yuan(m) for m in materials])

        if path == '/api/recipes':
            conn = get_db()
            recipes = conn.execute('SELECT * FROM recipes ORDER BY id').fetchall()
            for r in recipes:
                r['materials'] = conn.execute('''
                    SELECT rm.id, m.id as material_id, m.name, rm.amount_grams,
                           m.price_fen_per_gram
                    FROM recipe_materials rm
                    JOIN materials m ON rm.material_id = m.id
                    WHERE rm.recipe_id = ?
                ''', (r['id'],)).fetchall()
                total_fen = 0
                for m in r['materials']:
                    cost_fen = int(round(m['amount_grams'] * m['price_fen_per_gram']))
                    m['price_per_gram'] = fen_to_yuan(m['price_fen_per_gram'])
                    del m['price_fen_per_gram']
                    total_fen += cost_fen
                r['total_cost'] = fen_to_yuan(total_fen)
            conn.close()
            return self.end_json(recipes)

        if path.startswith('/api/recipes/'):
            recipe_id = path.split('/')[-1]
            conn = get_db()
            recipe = conn.execute('SELECT * FROM recipes WHERE id = ?', (recipe_id,)).fetchone()
            if not recipe:
                conn.close()
                return self.end_json({'error': '配方不存在'}, 404)
            recipe['materials'] = conn.execute('''
                SELECT rm.id, m.id as material_id, m.name, rm.amount_grams,
                       m.price_fen_per_gram
                FROM recipe_materials rm
                JOIN materials m ON rm.material_id = m.id
                WHERE rm.recipe_id = ?
            ''', (recipe_id,)).fetchall()
            total_fen = 0
            for m in recipe['materials']:
                cost_fen = int(round(m['amount_grams'] * m['price_fen_per_gram']))
                m['price_per_gram'] = fen_to_yuan(m['price_fen_per_gram'])
                del m['price_fen_per_gram']
                total_fen += cost_fen
            recipe['total_cost'] = fen_to_yuan(total_fen)
            conn.close()
            return self.end_json(recipe)

        self.send_error(404)

    def do_POST(self):
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path

        if path == '/api/materials':
            data = self.read_body()
            conn = get_db()
            try:
                price_fen = yuan_to_fen(data['price_per_gram'])
                cur = conn.execute('''
                    INSERT INTO materials (name, price_fen_per_gram, stock_grams)
                    VALUES (?, ?, ?)
                ''', (data['name'], price_fen, data.get('stock_grams', 0)))
                conn.commit()
                new_id = cur.lastrowid
                mat = conn.execute('SELECT * FROM materials WHERE id = ?', (new_id,)).fetchone()
                conn.close()
                return self.end_json(mat_with_yuan(mat))
            except sqlite3.IntegrityError:
                conn.close()
                return self.end_json({'error': '原料名已存在'}, 400)

        if path == '/api/recipes':
            data = self.read_body()
            conn = get_db()
            try:
                cur = conn.execute('INSERT INTO recipes (name, instructions) VALUES (?, ?)',
                               (data['name'], data.get('instructions', '')))
                recipe_id = cur.lastrowid
                for mat in data['materials']:
                    conn.execute('''
                        INSERT INTO recipe_materials (recipe_id, material_id, amount_grams)
                        VALUES (?, ?, ?)
                    ''', (recipe_id, mat['material_id'], mat['amount_grams']))
                conn.commit()
                conn.close()
                return self.end_json({'id': recipe_id, 'name': data['name']})
            except sqlite3.IntegrityError:
                conn.close()
                return self.end_json({'error': '配方名已存在'}, 400)

        if path.startswith('/api/recipes/') and path.endswith('/make'):
            recipe_id = path.split('/')[-2]
            conn = get_db()

            recipe = conn.execute('SELECT * FROM recipes WHERE id = ?', (recipe_id,)).fetchone()
            if not recipe:
                conn.close()
                return self.end_json({'error': '配方不存在'}, 404)

            mats = conn.execute('''
                SELECT m.id, m.name, m.stock_grams, rm.amount_grams
                FROM recipe_materials rm
                JOIN materials m ON rm.material_id = m.id
                WHERE rm.recipe_id = ?
            ''', (recipe_id,)).fetchall()

            insufficient = []
            for m in mats:
                if m['stock_grams'] < m['amount_grams']:
                    insufficient.append({
                        'name': m['name'],
                        'need': m['amount_grams'],
                        'have': m['stock_grams']
                    })

            if insufficient:
                conn.close()
                return self.end_json({
                    'error': '原料不足',
                    'insufficient': insufficient
                }, 400)

            try:
                conn.execute('BEGIN')
                all_ok = True
                for m in mats:
                    cur = conn.execute(
                        'UPDATE materials SET stock_grams = stock_grams - ? WHERE id = ? AND stock_grams >= ?',
                        (m['amount_grams'], m['id'], m['amount_grams'])
                    )
                    if cur.rowcount != 1:
                        all_ok = False
                        break
                if all_ok:
                    conn.execute('COMMIT')
                    conn.close()
                    return self.end_json({'success': True})
                else:
                    conn.execute('ROLLBACK')
                    conn.close()
                    return self.end_json({'error': '原料不足，并发冲突'}, 400)
            except Exception:
                conn.execute('ROLLBACK')
                conn.close()
                return self.end_json({'error': '制作失败'}, 500)

        self.send_error(404)

    def do_PUT(self):
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path

        if path.startswith('/api/materials/'):
            mat_id = path.split('/')[-1]
            data = self.read_body()
            conn = get_db()
            price_fen = yuan_to_fen(data['price_per_gram'])
            conn.execute('''
                UPDATE materials SET name = ?, price_fen_per_gram = ?, stock_grams = ?
                WHERE id = ?
            ''', (data['name'], price_fen, data['stock_grams'], mat_id))
            conn.commit()
            mat = conn.execute('SELECT * FROM materials WHERE id = ?', (mat_id,)).fetchone()
            conn.close()
            if mat:
                return self.end_json(mat_with_yuan(mat))
            return self.end_json({'error': '原料不存在'}, 404)

        self.send_error(404)

    def do_DELETE(self):
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path

        if path.startswith('/api/materials/'):
            mat_id = path.split('/')[-1]
            conn = get_db()
            conn.execute('DELETE FROM recipe_materials WHERE material_id = ?', (mat_id,))
            conn.execute('DELETE FROM materials WHERE id = ?', (mat_id,))
            conn.commit()
            conn.close()
            return self.end_json({'success': True})

        if path.startswith('/api/recipes/'):
            recipe_id = path.split('/')[-1]
            conn = get_db()
            conn.execute('DELETE FROM recipe_materials WHERE recipe_id = ?', (recipe_id,))
            conn.execute('DELETE FROM recipes WHERE id = ?', (recipe_id,))
            conn.commit()
            conn.close()
            return self.end_json({'success': True})

        self.send_error(404)

    def log_message(self, format, *args):
        pass

if __name__ == '__main__':
    init_db()
    print('手工皂配方管理工具已启动: http://localhost:8080')
    http.server.HTTPServer(('127.0.0.1', 8080), Handler).serve_forever()
