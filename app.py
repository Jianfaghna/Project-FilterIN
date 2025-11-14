from flask import Flask, render_template, request, redirect, session, url_for, flash, jsonify
import gspread
import pymysql
from google.oauth2.service_account import Credentials
import pandas as pd
from datetime import datetime
import re
import traceback

app = Flask(__name__)
app.secret_key = 'your_secret_key'
app.jinja_env.globals.update(min=min)

# --- FUNGSI STABIL UNTUK KONEKSI DB KE MYSQL ---
def get_db_connection():
    db = pymysql.connect(
        host="localhost",
        user="root",
        password="",
        database="user_db",
        cursorclass=pymysql.cursors.DictCursor # Menambahkan DictCursor
    )
    return db

# Autentikasi ke Google Sheets
SCOPES = ['https://www.googleapis.com/auth/spreadsheets']
creds = Credentials.from_service_account_file('credentials.json', scopes=SCOPES)
client = gspread.authorize(creds)

# dictionary untuk menyimpan banyak ID
SPREADSHEET_IDS = {
    'upload': '1XUF1ouXjo7Od5qq9r84lJmgXDhyhgpWuA2NvZNRtgTA',
    'kendala': '1DnTNp95IbLU1Rta3vF-IGk3kvu47WWmHkaxoRPtjWJ8',
    'ODP' : '19g1D9AjCO82_5hHENfPXMpQgt_3ULdFVSZ-o17DOm_I',
    'PSRE' : '16xuf9NuNnHsk_Nv31Ynb7URDSHAo5EKx3atZh5HLguE'
}

# nested dictionary untuk nama-nama sheet
SHEET_NAMES = {
    'upload': {
        '04': 'BIMA MASTER',
        '05': 'KPRO',
        '06': 'BIMA'
    },
    'kendala': {
        'bima_fresh': 'IMPORT BIMA (FRESH)',
        'kendalamaster': 'DB KENDALA (MASTER)',
        'unsc': 'DB UNSC (END STATE)',
        'laporan': 'NEW SUMMARY',
        'tabsum' : 'RECAP REPORT'
    },
    'ODP' : {
        'validasi': 'MONITORING EXPAND 1:2' 
    }
}

def prepare_dataframe_for_sheets(df):
    # Ubah semua timestamp menjadi format string YYYY-MM-DD
    for col in df.select_dtypes(include=['datetime64[ns]']).columns:
        df[col] = df[col].dt.strftime('%Y-%m-%d')
    
    # Isi sel kosong (NaN) dengan string kosong
    df = df.fillna("")
    
    return df

# --- Replikasi Fungsi Automation pada sheet DB Kendala Master ---
def map_sto_to_datel(sto):
    sto_datel_map = {
        'GOM': 'KEBUMEN', 
        'KAK': 'KEBUMEN', 
        'KBM': 'KEBUMEN', 
        'KTW': 'KEBUMEN',
        'MGE': 'MAGELANG', 
        'MTY': 'MAGELANG',
        'SWT': 'MUNTILAN', 
        'MUN': 'MUNTILAN',
        'PWJ': 'PWREJO', 
        'KTA': 'PWREJO',
        'TEM': 'TMNGGUNG', 
        'PRN': 'TMNGGUNG',
        'WOS': 'WONOSOBO'
    }
    return sto_datel_map.get(str(sto).strip().upper(), '')

def handle_status_resume(status_resume):
    status_str = str(status_resume).strip()
    if status_str in ('OSS - FALLOUT', '7 | OSS - FALLOUT'):
        return 'FALLOUT'
    elif status_str == 'MIA - INVALID SURVEY':
        return 'INVALID SURVEY'
    elif status_str == 'WORKFAIL':
        return 'WORKFAIL'
    return status_str

def format_date_for_sheets(date_obj):
    # Menggunakan pd.to_datetime lebih kuat untuk menangani berbagai format
    try:
        # Konversi ke datetime, abaikan jika error (misal sudah string)
        dt = pd.to_datetime(date_obj, errors='coerce')
        # Jika berhasil konversi dan bukan NaT (Not a Time), format
        if not pd.isna(dt):
            return dt.strftime('%d/%m/%Y')
    except Exception:
        pass
    # Kembalikan string aslinya jika gagal
    return str(date_obj)

def clean_headers(headers):
    """
    Memberi nama unik untuk header yang kosong atau duplikat.
    Contoh: ['Nama', '', 'Email', ''] -> ['Nama', 'UNUSED_COLUMN_1', 'Email', 'UNUSED_COLUMN_3']
    Contoh: ['Nama', 'Email', 'Nama'] -> ['Nama', 'Email', 'Nama_1']
    """
    seen = {}
    new_headers = []
    for i, header in enumerate(headers):
        header = str(header).strip()

        if header == '':
            # Beri nama unik untuk kolom kosong
            new_header = f'UNUSED_COLUMN_{i}'
        elif header in seen:
            # Jika duplikat, tambahkan angka
            seen[header] += 1
            new_header = f'{header}_{seen[header]}'
        else:
            # Header unik
            seen[header] = 0
            new_header = header
        new_headers.append(new_header)
    return new_headers

# Fungsi Inti Automation 
def sync_bima_to_kendala():
    try:
        app.logger.info("Membuka spreadsheet KENDALA...")
        kendala_spreadsheet = client.open_by_key(SPREADSHEET_IDS['kendala'])

        # BACA DATA
        app.logger.info("Membaca data BIMA dan KENDALA...")
        bima_sheet = kendala_spreadsheet.worksheet(SHEET_NAMES['kendala']['bima_fresh'])
        kendala_sheet = kendala_spreadsheet.worksheet(SHEET_NAMES['kendala']['kendalamaster'])

        bima_data = bima_sheet.get_all_values()
        kendala_data = kendala_sheet.get_all_values() # Anggap header di baris 2

        if not bima_data or len(bima_data) < 2:
             return {"status": "success", "message": "Tidak ada data di IMPORT BIMA (FRESH)."}
        
        # PETAKAN DATA KENDALA (ORDER_ID -> Nomor Baris) 
        kendala_header_row_index = 1 
        kendala_headers = [str(h).strip() for h in kendala_data[kendala_header_row_index]]
        
        try:
            order_id_col_idx = kendala_headers.index('ORDER_ID')
        except ValueError:
             return {"status": "error", "message": "Kritis: Kolom 'ORDER_ID' tidak ditemukan di Baris 2 DB KENDALA."}

        # Data dimulai dari Baris 3 (index 2 di kendala_data)
        existing_order_map = {}
        for i in range(kendala_header_row_index + 1, len(kendala_data)):
            # Pastikan baris memiliki cukup kolom sebelum mengaksesnya
            if len(kendala_data[i]) > order_id_col_idx:
                oid = str(kendala_data[i][order_id_col_idx]).strip()
                if oid:
                    existing_order_map[oid] = i + 1 # +1 karena Google Sheet mulai dari baris 1

        # PERSIAPAN DATA BIMA 
        bima_headers = [str(h).strip() for h in bima_data[0]]
        # Indeks kolom di BIMA
        try:
            bi_wonum = bima_headers.index('Workorder')
            bi_orderid = bima_headers.index('HELPER ORDER ID')
            bi_deviceid = bima_headers.index('SC Order No/Track ID/CSRM No')
            bi_sto = bima_headers.index('Workzone')
            bi_status = bima_headers.index('Status')
            bi_suberror = bima_headers.index('SUBERRORCODE')
            bi_memo = bima_headers.index('ENGINEERMEMO')
            bi_odate = bima_headers.index('TGL_CREATE')
            bi_udate = bima_headers.index('TGL_UPDATE_STATUS')
        except ValueError as e:
             return {"status": "error", "message": f"Header BIMA hilang: {e}"}

        updates = [] # Untuk batch_update (data yang sudah ada)
        appends = [] # Untuk append_rows (data baru)

        # LOOPING UTAMA 
        app.logger.info("Memproses data...")
        for row in bima_data[1:]: # Mulai dari data (baris ke-2)
            # Pastikan baris memiliki cukup kolom
            if len(row) <= max(bi_wonum, bi_orderid, bi_deviceid, bi_sto, bi_status, bi_suberror, bi_memo, bi_odate, bi_udate):
                continue

            order_id = str(row[bi_orderid]).strip()
            if not order_id: continue

            # Siapkan nilai untuk 10 kolom (B sampai K), sesuai urutan: WONUM, ORDER_ID, DEVICE_ID, STO, DATEL, STATUS, SUB_ERR, MEMO, O_DATE, U_DATE
            new_values = [
                row[bi_wonum],
                order_id,
                row[bi_deviceid],
                row[bi_sto],
                map_sto_to_datel(row[bi_sto]),
                handle_status_resume(row[bi_status]),
                str(row[bi_suberror]).upper(),
                row[bi_memo],
                format_date_for_sheets(row[bi_odate]),
                format_date_for_sheets(row[bi_udate])
            ]

            if order_id in existing_order_map:
                # --- KASUS UPDATE ---
                row_num = existing_order_map[order_id]
                # Update kolom ke-2 (B) sampai 10 kolom setelahnya.
                # Range di Sheet: B{row_num}:K{row_num}
                range_a1 = f"B{row_num}:K{row_num}"
                updates.append({
                    'range': range_a1,
                    'values': [new_values]
                })
            else:
                # --- KASUS APPEND ---
                # String kosong '' di depan adalah untuk Kolom A
                appends.append([''] + new_values)

        # EKSEKUSI (Batch Update & Append)
        if updates:
            app.logger.info(f"Mengupdate {len(updates)} baris yang sudah ada...")
            kendala_sheet.batch_update(updates, value_input_option='USER_ENTERED')
        
        if appends:
            app.logger.info(f"Menambahkan {len(appends)} baris baru...")

            # len(kendala_data) adalah jumlah baris yang ada SAAT INI, baris baru dimulai dari len(kendala_data) + 1
            next_row_num = len(kendala_data) + 1
            
            # MENAMBAH baris baru di grid
            try:
                kendala_sheet.add_rows(len(appends))
                app.logger.info(f"Berhasil menambah {len(appends)} baris baru ke grid.")
            except Exception as e:
                app.logger.error(f"Gagal menambah baris ke sheet: {e}")
                return {"status": "error", "message": f"Gagal menambah baris ke grid sheet: {e}"}

            append_updates = []
            
            # Buat daftar update 'bedah' untuk setiap baris baru
            for i, row_to_append in enumerate(appends):
                # row_to_append adalah list 11-item: ['', wonum, orderid, ...]
                
                # Hitung nomor baris di sheet
                current_new_row = next_row_num + i
                
                # Tentukan range: A{row}:K{row} (11 kolom)
                range_a1 = f"A{current_new_row}:K{current_new_row}"
                
                append_updates.append({
                    'range': range_a1,
                    'values': [row_to_append] # Kirim sebagai list of list
                })

            # Jalankan batch_update untuk data BARU
            if append_updates:
                kendala_sheet.batch_update(append_updates, value_input_option='USER_ENTERED')

        total_processed = len(updates) + len(appends)
        app.logger.info(f"Selesai. Update: {len(updates)}, Append: {len(appends)}")
        return {
            "status": "success", 
            "message": f"Sukses! Diperbarui: {len(updates)}, Ditambah: {len(appends)} data."
        }

    except Exception as e:
        app.logger.error(f"Error: {e}")
        traceback.print_exc()
        return {"status": "error", "message": str(e)}
    
def move_kendala_to_unsc():
    try:
        app.logger.info("Membuka spreadsheet KENDALA...")
        kendala_spreadsheet = client.open_by_key(SPREADSHEET_IDS['kendala'])
        kendala_sheet = kendala_spreadsheet.worksheet(SHEET_NAMES['kendala']['kendalamaster'])
        unsc_sheet = kendala_spreadsheet.worksheet(SHEET_NAMES['kendala']['unsc'])

        # Baca KENDALA
        app.logger.info("Membaca DB KENDALA (MASTER)...")
        kendala_values = kendala_sheet.get_all_values()
        if len(kendala_values) < 3:
            return {"status": "success", "message": "DB KENDALA (MASTER) kosong, tidak ada data untuk dipindah."}

        kendala_raw_headers = kendala_values[1] # Header di Baris 2
        kendala_cleaned_headers = clean_headers(kendala_raw_headers)
        
        kendala_df = pd.DataFrame(kendala_values[2:], columns=kendala_cleaned_headers)

        # Filter Data 
        app.logger.info("Memfilter data...")
        
        feedback_col = 'FEEDBACK ASO'
        cek_db_col = 'CEK DB UNSC'

        if feedback_col not in kendala_df.columns or cek_db_col not in kendala_df.columns:
            app.logger.error(f"Kolom '{feedback_col}' or '{cek_db_col}' tidak ditemukan.")
            return {"status": "error", "message": "Kolom filter (FEEDBACK ASO / CEK DB UNSC) tidak ditemukan."}

        mask = (kendala_df[feedback_col].str.strip() == 'VERIVIKASI UNSC') & \
               (kendala_df[cek_db_col].str.strip() == 'BELUM ADA')
        
        df_to_move = kendala_df[mask].copy()

        if df_to_move.empty:
            app.logger.info("Tidak ada data yang memenuhi kriteria untuk dipindah.")
            return {"status": "success", "message": "Tidak ada data (VERIVIKASI UNSC / BELUM ADA) untuk dipindah."}

        app.logger.info(f"Ditemukan {len(df_to_move)} data untuk dipindah.")

        # Siapkan Data untuk Ditulis
        cols_to_copy_indices = list(range(2, 10)) 
        cols_to_copy_names = [kendala_cleaned_headers[i] for i in cols_to_copy_indices]
        
        data_to_move = df_to_move[cols_to_copy_names]
        data_to_move.insert(0, 'EMPTY_COL_FOR_A', '')
        values_to_append = data_to_move.values.tolist()

        # Tulis ke UNSC
        app.logger.info("Menulis data ke DB UNSC (END STATE)...")
        
        # Cari baris kosong pertama berdasarkan data di Kolom B (ORDER_ID)
        unsc_col_b_values = unsc_sheet.col_values(2) # Kolom B adalah 2
        start_row = len(unsc_col_b_values) + 1 # Misal: 1209 data + 1 = baris 1210
        
        # DB UNSC juga punya header 2 baris
        if start_row < 3:
            start_row = 3
        
        app.logger.info(f"Data terakhir di UNSC ditemukan di baris {start_row - 1}. Menulis mulai baris {start_row}.")
        
        num_rows_to_add = len(values_to_append)

        # Cek apakah kita perlu menambah grid
        current_grid_max_row = unsc_sheet.row_count
        if start_row + num_rows_to_add > current_grid_max_row:
            rows_needed = (start_row + num_rows_to_add) - current_grid_max_row
            unsc_sheet.add_rows(rows_needed)
            app.logger.info(f"Menambah {rows_needed} baris ke grid UNSC.")

        # Tentukan range (A sampai I) - 9 kolom
        range_to_write = f"A{start_row}:I{start_row + num_rows_to_add - 1}"
        
        unsc_sheet.update(range_to_write, values_to_append, value_input_option='USER_ENTERED')

        # Update Status di KENDALA
        app.logger.info("Pembaruan status di KENDALA dilewati, ditangani oleh rumus sheet.")

        app.logger.info(f"Selesai. {len(df_to_move)} data dipindahkan ke UNSC.")
        return {
            "status": "success", 
            "message": f"Sukses! {len(df_to_move)} data berhasil dipindahkan ke DB UNSC."
        }

    except Exception as e:
        app.logger.error(f"Error saat pindah ke UNSC: {e}")
        traceback.print_exc()
        return {"status": "error", "message": str(e)}

def get_sheet_data():
    """
    Membaca data dari spreadsheet MONITORING EXPAND 1:2 dan mengembalikan header + data mulai baris ke-3
    """
    try:
        # Ambil ID dan nama sheet dari dictionary
        spreadsheet_key = SPREADSHEET_IDS['ODP']
        sheet_name = SHEET_NAMES['ODP']['validasi']

        # Buka spreadsheet dan worksheet
        sh = client.open_by_key(spreadsheet_key)
        worksheet = sh.worksheet(sheet_name)

        # Ambil semua data dari sheet
        all_data = worksheet.get_all_values()

        # Validasi isi sheet
        if not all_data or len(all_data) < 3:
            raise ValueError("Tidak ada data yang cukup di MONITORING EXPAND 1:2")

        # Baris ke-1 adalah header
        header = all_data[2]

        # Mulai data dari baris ke-3
        data = all_data[3:]

        return header, data

    except Exception as e:
        print(f"❌ Gagal mengambil data ODP FULL: {e}")
        return [], []

def get_summary_data():
    """
    Mengambil tujuh tabel dari sheet 'RECAP REPORT'
    - Tabel1: range B6:E19
    - Tabel2: range C32:H37
    - Tabel3: range B53:J66
    - Tabel4: range Q1:Q76
    - Tabel5: range Q77:Q152
    - Tabel6: range S1:S76
    - Tabel7: range S77:S152
    """
    try:
        spreadsheet_key = SPREADSHEET_IDS['kendala']
        sheet_name = SHEET_NAMES['kendala']['tabsum']

        sh = client.open_by_key(spreadsheet_key)
        worksheet = sh.worksheet(sheet_name)

        # ---- Helper function untuk parsing tabel ----
        def parse_table(data):
            if not data:
                return [], []
            max_cols = max(len(row) for row in data)
            header = data[0]
            rows = [row + [""] * (max_cols - len(row)) for row in data[1:]]
            return header, rows

        # ---- Tabel 1–7 ----
        data1 = worksheet.get("B6:E19")
        data2 = worksheet.get("C32:H37")
        data3 = worksheet.get("B53:J66")
        data4 = worksheet.get("Q1:Q76")
        data5 = worksheet.get("Q77:Q152")
        data6 = worksheet.get("S1:S76")
        data7 = worksheet.get("S77:S152")

        header1, rows1 = parse_table(data1)
        header2, rows2 = parse_table(data2)
        header3, rows3 = parse_table(data3)
        header4, rows4 = parse_table(data4)
        header5, rows5 = parse_table(data5)
        header6, rows6 = parse_table(data6)
        header7, rows7 = parse_table(data7)

        return (
            header1, rows1,
            header2, rows2,
            header3, rows3,
            header4, rows4,
            header5, rows5,
            header6, rows6,
            header7, rows7
        )

    except Exception as e:
        print(f"❌ Gagal mengambil data summary: {e}")
        return [], [], [], [], [], [], [], [], [], [], [], [], [], []

def get_tati_data():
    """
    Mengambil dua tabel dari sheet 'TATI'
    - Tabel1: range B2:O10
    - Tabel2: range R2:AX10
    """
    try:
        spreadsheet_key = SPREADSHEET_IDS['kendala']
        sheet_name = 'TATI'        

        sh = client.open_by_key(spreadsheet_key)
        worksheet = sh.worksheet(sheet_name)

        # Ambil data dari kedua range
        data1 = worksheet.get("B2:O10")
        data2 = worksheet.get("R2:AX10")

        # Helper parsing tabel
        def parse_table(data):
            if not data:
                return [], []
            max_cols = max(len(row) for row in data)
            header = data[0]
            rows = [row + [""] * (max_cols - len(row)) for row in data[1:]]
            return header, rows

        header1, rows1 = parse_table(data1)
        header2, rows2 = parse_table(data2)

        return header1, rows1, header2, rows2

    except Exception as e:
        print(f"❌ Gagal mengambil data TATI: {e}")
        return [], [], [], []

def get_lapvalidasiodp_data():
    """
    Mengambil empat tabel dari sheet 'LAP VALIDASI ODP'
    - Tabel 1: range O5:S20
    - Tabel 2: range V5:V33
    - Tabel 3: range Z5:AD26
    - Tabel 4: range AF5:AF26
    """
    try:
        spreadsheet_key = SPREADSHEET_IDS['kendala']
        sheet_name = 'LAP VALIDASI ODP'

        sh = client.open_by_key(spreadsheet_key)
        worksheet = sh.worksheet(sheet_name)

        # Ambil keempat range tabel
        data1 = worksheet.get("O5:S20")
        data2 = worksheet.get("V5:V33")
        data3 = worksheet.get("Z5:AD26")
        data4 = worksheet.get("AF5:AF26")

        # Fungsi bantu untuk parsing tabel
        def parse_table(data):
            if not data:
                return [], []
            max_cols = max(len(row) for row in data)
            header = data[0]
            rows = [row + [""] * (max_cols - len(row)) for row in data[1:]]
            return header, rows

        header1, rows1 = parse_table(data1)
        header2, rows2 = parse_table(data2)
        header3, rows3 = parse_table(data3)
        header4, rows4 = parse_table(data4)

        return header1, rows1, header2, rows2, header3, rows3, header4, rows4

    except Exception as e:
        print(f"❌ Gagal mengambil data LAP VALIDASI ODP: {e}")
        return [], [], [], [], [], [], [], []

def get_newsummarykendala_data():
    """
    Mengambil data 8 tabel dari sheet 'NEW SUMMARY'
    """
    try:
        spreadsheet_key = SPREADSHEET_IDS['kendala']
        sheet_name = 'NEW SUMMARY'

        sh = client.open_by_key(spreadsheet_key)
        worksheet = sh.worksheet(sheet_name)

        # --- Tabel 1 ---
        data1 = worksheet.get("B6:H25")
        # --- Tabel 2 ---
        data2 = worksheet.get("K6:P25")
        # --- Tabel 3 ---
        data3 = worksheet.get("S6:AA25")
        # --- Tabel 4 ---
        data4 = worksheet.get("B45:E60")
        # --- Tabel 5 ---
        data5 = worksheet.get("K45:O60")
        # --- Tabel 6 ---
        data6 = worksheet.get("S45:X60")
        # --- Tabel 7 ---
        data7 = worksheet.get("B69:H85")
        # --- Tabel 8 ---
        data8 = worksheet.get("L68:S85")

        def normalize(data):
            if not data:
                return [], []
            max_cols = max(len(row) for row in data)
            header = data[0]
            rows = [row + [""] * (max_cols - len(row)) for row in data[1:]]
            return header, rows

        h1, r1 = normalize(data1)
        h2, r2 = normalize(data2)
        h3, r3 = normalize(data3)
        h4, r4 = normalize(data4)
        h5, r5 = normalize(data5)
        h6, r6 = normalize(data6)
        h7, r7 = normalize(data7)
        h8, r8 = normalize(data8)

        return (
            h1, r1,
            h2, r2,
            h3, r3,
            h4, r4,
            h5, r5,
            h6, r6,
            h7, r7,
            h8, r8
        )

    except Exception as e:
        print(f"❌ Gagal mengambil data NEW SUMMARY: {e}")
        return ([], [], [], [], [], [], [], [], [], [], [], [], [], [], [], [])

@app.route('/sync-bima', methods=['POST'])
def api_sync_bima():
        
    app.logger.info("Menerima permintaan sinkronisasi BIMA...")
    result = sync_bima_to_kendala()
    
    if result['status'] == 'success':
        return jsonify(result), 200
    else:
        return jsonify(result), 500

@app.context_processor
def inject_user_to_all_templates():
    """Membuat info user tersedia di SEMUA template (cth: base.html)"""
    if 'user' in session:
        return dict(user_nama=session['user'].get('nama'))
    return dict()

@app.route('/')
def home():
    if 'user' not in session:
        return redirect(url_for('login'))
    return redirect(url_for('dashboard'))

@app.route('/login', methods=['GET', 'POST'])
def login():
    if 'user' in session:
        return redirect(url_for('dashboard'))
        
    if request.method == 'POST':
        username = request.form['username']
        password_dari_form = request.form['password']

        db = get_db_connection()
        cursor = db.cursor()
        
        query = "SELECT * FROM users WHERE username=%s"
        cursor.execute(query, (username,))
        user = cursor.fetchone() 
        
        cursor.close()
        db.close()

        # Membandingkan password teks biasa
        if user and user['password'] == password_dari_form:
            session['user'] = {'nama': user['nama'], 'username': user['username']}
            flash("Login berhasil!", "success")
            return redirect(url_for('dashboard'))
        else:
            flash("Username atau password salah.", "error")
            return render_template("login.html")

    return render_template("login.html")

@app.route('/logout')
def logout():
    session.clear()
    return redirect(url_for('login'))

@app.route('/ganti_password', methods=['GET', 'POST'])
def ganti_password():
    if 'user' not in session:
        return redirect(url_for('login'))

    if request.method == 'POST':
        username = session['user']['username']
        old_password = request.form['old_password']
        new_password = request.form['new_password'] # Ini password teks biasa

        db = get_db_connection()
        cursor = db.cursor()
        
        cursor.execute("SELECT password FROM users WHERE username = %s", (username,))
        user = cursor.fetchone()

        # Membandingkan password teks biasa
        if user and user['password'] == old_password:
            
            # Menyimpan password baru sebagai teks biasa
            cursor.execute("UPDATE users SET password = %s WHERE username = %s", (new_password, username))
            db.commit()
            
            flash("Password berhasil diganti.", "success")
        else:
            flash("Password lama salah.", "error")
            
        cursor.close()
        db.close()
        
        return redirect(url_for('ganti_password'))

    return render_template("ganti_password.html")

@app.route('/dashboard')
def dashboard():
    if 'user' not in session:
        return redirect(url_for('login'))
    return render_template("dashboard.html", user=session['user'])

@app.route('/upload')
def upload():
    if 'user' not in session:
        return redirect(url_for('login'))
    return render_template("upload.html", user=session['user'])

@app.route('/tabel')
def tabel():
    if 'user' not in session:
        return redirect(url_for('login'))

    kelas = request.args.get('kelas', '04') 
    error = None
    data_html = None
    pagination = {} 

    try:
        # default ke halaman 1
        current_page = request.args.get('p', 1, type=int)
        per_page = 50  # Jumlah baris data per halaman
 
        spreadsheet_key = SPREADSHEET_IDS['upload']
        sheet_name = SHEET_NAMES['upload'][kelas]
        
        sh = client.open_by_key(spreadsheet_key)
        worksheet = sh.worksheet(sheet_name)
        all_data = worksheet.get_all_values()

        if not all_data:
            raise ValueError("Tidak ada data di spreadsheet.")

        # Pisahkan header dan baris data
        if kelas in ['05', '04']:  # BIMA MASTER & KPRO
            header = all_data[1] if len(all_data) > 2 else []
            rows = all_data[2:] if len(all_data) > 2 else []
        else:  # BIMA
            header = all_data[0] if len(all_data) > 1 else []
            rows = all_data[1:] if len(all_data) > 1 else []
        
        if not rows:
            raise ValueError("Tidak ada baris data untuk ditampilkan.")

        # Perhitungan total data dan potong data untuk halaman saat ini
        total_rows = len(rows)
        start_index = (current_page - 1) * per_page
        end_index = start_index + per_page
        
        paginated_rows = rows[start_index:end_index]

        # DataFrame hanya dari data halaman ini
        df = pd.DataFrame(paginated_rows, columns=header)
        data_html = df.to_html(classes='data', index=False, border=0)

        # Total halaman untuk navigasi
        total_pages = (total_rows + per_page - 1) // per_page
        
        # pagination 
        pagination = {
            'current_page': current_page,
            'total_pages': total_pages,
            'total_rows': total_rows,
            'per_page': per_page,
            'start_index': start_index
        }

    except Exception as e:
        error = f"Gagal memuat data: {e}"
        return render_template(
            "tabel.html", 
            error=error, 
            user=session['user'], 
            kelas=kelas, 
            data=None,
            pagination=pagination 
        )

    return render_template(
        "tabel.html",
        data={kelas: data_html},
        user=session['user'],
        kelas=kelas,
        error=error,
        pagination=pagination
    )

@app.route('/filter', methods=['POST'])
def filter_data():
    if 'user' not in session:
        return redirect(url_for('login'))

    kelas = request.form['kelas']
    file = request.files['file']

    try:
        df = pd.read_excel(file)

        # Memastikan semua kolom ada
        required_cols = ['SC Order No/Track ID/CSRM No', 'CRM Order Type', 'Status']
        if not all(col in df.columns for col in required_cols):
            flash("Kolom wajib tidak lengkap di file!", "error")
            return redirect(url_for('upload'))

        filtered = df[
            df['SC Order No/Track ID/CSRM No'].astype(str).str.contains('WSA', case=False, na=False) &
            df['CRM Order Type'].isin(['CREATE', 'MIGRATE']) &
            (df['Status'] == 'WORKFAIL')
        ]

        cleaned_df = prepare_dataframe_for_sheets(filtered)

        spreadsheet_key = SPREADSHEET_IDS['upload']
        sheet_name = SHEET_NAMES['upload'][kelas]
        worksheet = client.open_by_key(spreadsheet_key).worksheet(sheet_name)

        # Ambil header dari baris ke-2 (kecuali untuk kelas '06' yang ada di baris pertama)
        all_data = worksheet.get_all_values()
        header_row = 1 if kelas == '06' else 2
        old_header = all_data[header_row - 1] if len(all_data) >= header_row else []

        # Batas kolom maksimal yang boleh diupdate (misal sampai 'Z')
        max_update_col_index = gspread.utils.a1_to_rowcol('Z1')[1]
        safe_header = old_header[:max_update_col_index]

        # Sinkronisasi cleaned_df agar hanya berisi kolom yang ada di safe_header
        cleaned_df = cleaned_df[[col for col in safe_header if col in cleaned_df.columns]]

        # Tambahkan kolom kosong jika ada kolom di safe_header tapi tidak di cleaned_df
        for col in safe_header:
            if col not in cleaned_df.columns:
                cleaned_df[col] = ''

        # Urutkan kolom cleaned_df sesuai safe_header
        cleaned_df = cleaned_df.reindex(columns=safe_header)

        # Hapus isi data lama pada kolom A sampai Z
        existing_rows = len(all_data)
        worksheet.batch_clear([f"A{header_row + 1}:Z{existing_rows}"])

        # Update ulang header
        worksheet.update(f"A{header_row}", [safe_header], value_input_option='USER_ENTERED')

        # Siapkan data dan update ke spreadsheet
        if not cleaned_df.empty:
            values = cleaned_df.fillna('').astype(str).values.tolist()
            worksheet.update(f"A{header_row + 1}", values, value_input_option='USER_ENTERED')

        flash("Spreadsheet berhasil diupdate.", "success")

    except Exception as e:
        flash(f"Gagal memfilter dan mengupdate data: {e}", "error")

    return redirect(url_for('tabel', kelas=kelas))

@app.route('/hapus_kolom', methods=['POST'])
def hapus_kolom():
    if 'user' not in session:
        return redirect(url_for('login'))

    kelas = request.form['kelas']
    file = request.files.get('file')

    if not file:
        flash("Tidak ada file diunggah.", "error")
        return redirect(url_for('upload'))

    filename = file.filename.lower()

    try:
        if filename.endswith('.xlsx'):
            df = pd.read_excel(file, engine='openpyxl')
        elif filename.endswith('.xls'):
            file.seek(0)
            first_bytes = file.read(50).lower()
            file.seek(0)
            if b"<html" in first_bytes or b"<style" in first_bytes:
                tables = pd.read_html(file)
                df = tables[0]
            else:
                df = pd.read_excel(file, engine='xlrd')
        elif filename.endswith('.csv'):
            df = pd.read_csv(file)
        else:
            flash("Format file tidak didukung. Gunakan .xls, .xlsx, atau .csv", "error")
            return redirect(url_for('upload'))

        # Kolom dari file yang ingin dihapus
        columns_to_delete = ['CRMORDERTYPE', 'REGIONAL LAMA', 'DISTRICT LAMA', 'DATEL LAMA']
        df.drop(columns=[col for col in columns_to_delete if col in df.columns], inplace=True)

        # Ambil worksheet & header dari spreadsheet
        spreadsheet_key = SPREADSHEET_IDS['upload']
        sheet_name = SHEET_NAMES['upload'][kelas]
        worksheet = client.open_by_key(spreadsheet_key).worksheet(sheet_name)
        sheet_data = worksheet.get_all_values()

        if kelas in ['04', '05']:
            full_header = sheet_data[1] if len(sheet_data) > 1 else []
        else:
            full_header = sheet_data[0] if len(sheet_data) > 0 else []

        MAX_COLUMNS = 56
        header_limited = full_header[:MAX_COLUMNS]

        # Tangani header duplikat
        seen = set()
        safe_header = []
        for col in header_limited:
            if col not in seen:
                safe_header.append(col)
                seen.add(col)
            else:
                safe_header.append(None)

        # Susun data baris sesuai safe_header
        aligned_data = []
        for _, row in df.iterrows():
            aligned_row = []
            for col in safe_header:
                if col is None:
                    aligned_row.append('')
                elif col in df.columns:
                    val = row[col]
                    aligned_row.append('' if pd.isna(val) else str(val))
                else:
                    aligned_row.append('')
            aligned_data.append(aligned_row)

        # Hapus isi baris bawah tapi pertahankan baris 1 dan 2
        existing_rows = len(sheet_data)
        if existing_rows > 2:
            worksheet.batch_clear([f"A3:BD{existing_rows}"])

        # Tulis ulang header
        # worksheet.update('A2', [header_limited], value_input_option='USER_ENTERED')

        # Tulis ulang data mulai A3
        if aligned_data:
            worksheet.update('A3', aligned_data, value_input_option='USER_ENTERED')
        flash("Data berhasil diupdate ke spreadsheet.", "success")

    except Exception as e:
        flash(f"Gagal menghapus kolom dan mengupdate data: {e}", "error")

    return redirect(url_for('tabel', kelas=kelas))

@app.route('/kendala_master')
def kendala_master():
    if 'user' not in session:
        return redirect(url_for('login'))

    error = None
    pagination = {}
    data_to_render = []
    header_to_render = []
    feedback_options = [] 
    actual_options = [] 

    try:
        # Default ke halaman 1
        current_page = request.args.get('p', 1, type=int)
        per_page = 50  # Jumlah baris data per halaman

        # Buka spreadsheet dan ambil data
        spreadsheet_key = SPREADSHEET_IDS['kendala']
        sheet_name = SHEET_NAMES['kendala']['kendalamaster']
        
        sh = client.open_by_key(spreadsheet_key)
        worksheet = sh.worksheet(sheet_name)
        all_data = worksheet.get_all_values()
        
        if not all_data or len(all_data) < 4: # Periksa apakah data cukup
            raise ValueError("Tidak ada data di sheet Kendala Master.")

        # Pisahkan header dan semua baris data
        header = all_data[1]
        rows = all_data[3:] 
        
        if not rows:
            raise ValueError("Tidak ada baris data untuk ditampilkan.")

        # Buka worksheet
        options_worksheet = client.open_by_key(SPREADSHEET_IDS['kendala']).worksheet('Options')
        
        # Ambil semua nilai dari kolom pertama (A), hilangkan header jika ada
        feedback_options = options_worksheet.col_values(1)[1:] 
        actual_options = options_worksheet.col_values(2)[1:]

        # PROSES PAGINATION
        total_rows = len(rows)
        start_index = (current_page - 1) * per_page
        end_index = start_index + per_page
        
        # Slice DataFrame yang sudah bersih untuk halaman saat ini
        paginated_rows = rows[start_index:end_index]
        
        # Simpan header dan data mentah untuk di-render
        header_to_render = header
        data_to_render = paginated_rows

        # Hitung total halaman untuk navigasi
        total_pages = (total_rows + per_page - 1) // per_page
        
        pagination = {
            'current_page': current_page,
            'total_pages': total_pages,
            'total_rows': total_rows,
            'per_page': per_page,
            'start_index': start_index
        }

    except Exception as e:
        error = f"Gagal memuat data: {e}"
    
    # Kirim data mentah ke template
    return render_template(
        "kendalamaster.html", 
        user=session.get('user'),
        header=header_to_render,
        data=data_to_render,
        error=error,
        pagination=pagination,
        feedback_options=feedback_options,
        actual_options=actual_options 
    )

@app.route('/update_kendala', methods=['POST'])
def update_kendala():
    if 'user' not in session:
        return redirect(url_for('login'))

    try:
        # Kelompokkan data berdasarkan nomor baris
        updates_by_row = {}
        
        # Menggunakan Regex untuk mengekstrak nama kolom dan nomor baris
        pattern = re.compile(r'(.+?)\[(\d+)\]')

        for key, value in request.form.items():
            match = pattern.match(key)
            if match:
                column_name = match.group(1)
                row_number = int(match.group(2))
                
                # Inisialisasi dictionary untuk baris ini jika belum ada
                if row_number not in updates_by_row:
                    updates_by_row[row_number] = {}
                
                # Simpan nilai baru
                updates_by_row[row_number][column_name] = value

        # Buka worksheet
        spreadsheet_key = SPREADSHEET_IDS['kendala']
        sheet_name = SHEET_NAMES['kendala']['kendalamaster']
        worksheet = client.open_by_key(spreadsheet_key).worksheet(sheet_name)
        
        headers = worksheet.row_values(2) # Ambil header untuk mencari indeks kolom
        header_map = {header: i + 1 for i, header in enumerate(headers)}

        # Buat daftar sel yang akan diupdate untuk gspread
        cells_to_update = []
        for row_number, changes in updates_by_row.items():
            for column_name, new_value in changes.items():
                if column_name in header_map:
                    col_index = header_map[column_name]
                    # Buat objek Cell dan tambahkan ke daftar
                    cell = gspread.Cell(row=row_number, col=col_index, value=new_value)
                    cells_to_update.append(cell)

        # Update ke Google Sheet
        if cells_to_update:
            worksheet.update_cells(cells_to_update, value_input_option='USER_ENTERED')
            flash(f"Berhasil memperbarui {len(updates_by_row)} baris data.", "success")
        else:
            flash("Tidak ada perubahan yang disimpan.", "info")

    except Exception as e:
        flash(f"Gagal mengupdate data: {e}", "error")
    
    # Redirect kembali ke halaman sebelumnya
    return redirect(request.referrer or url_for('kendala_master'))

@app.route('/unsc')
def unsc():
    if 'user' not in session:
        return redirect(url_for('login'))
    
    try:
        # Buka worksheet 'unsc'
        spreadsheet_key = SPREADSHEET_IDS['kendala']
        sheet_name = SHEET_NAMES['kendala']['unsc'] 
        worksheet = client.open_by_key(spreadsheet_key).worksheet(sheet_name)
        
        all_data = worksheet.get_all_values()
        
        # Header ada di baris 2 (indeks 1)
        header = all_data[1] 
        data = all_data[2:]
        
        #  Logika Pagination
        page = request.args.get('p', 1, type=int)
        per_page = 50
        start_index = (page - 1) * per_page
        end_index = start_index + per_page
        total_rows = len(data)
        total_pages = (total_rows + per_page - 1) // per_page
        page_data = data[start_index:end_index]
        
        pagination_details = {
            'current_page': page,
            'per_page': per_page,
            'total_rows': total_rows,
            'total_pages': total_pages,
            'start_index': start_index
        }
        
        # Ambil opsi dropdown dari sheet 'Options'
        options_worksheet = client.open_by_key(spreadsheet_key).worksheet('Options')
        # Kolom C (indeks 3) untuk 'STATUS'
        unsc_status_options = options_worksheet.col_values(3)[1:] 
        # Kolom D (indeks 4) untuk 'VALIDASI TSEL'
        unsc_validasi_options = options_worksheet.col_values(4)[1:]

        return render_template(
            'unsc.html', 
            data=page_data, 
            header=header, 
            pagination=pagination_details,
            unsc_status_options=unsc_status_options,
            unsc_validasi_options=unsc_validasi_options
        )
        
    except Exception as e:
        flash(f"Gagal memuat halaman UNSC: {e}", "error")
        return render_template('unsc.html', error=str(e))

@app.route('/update_unsc', methods=['POST'])
def update_unsc():
    if 'user' not in session:
        return redirect(url_for('login'))

    try:
        # Logika untuk mem-parsing form
        updates_by_row = {}
        pattern = re.compile(r'(.+?)\[(\d+)\]')
        for key, value in request.form.items():
            match = pattern.match(key)
            if match:
                column_name = match.group(1)
                row_number = int(match.group(2))
                if row_number not in updates_by_row:
                    updates_by_row[row_number] = {}
                updates_by_row[row_number][column_name] = value

        # Buka worksheet
        spreadsheet_key = SPREADSHEET_IDS['kendala']
        sheet_name = SHEET_NAMES['kendala']['unsc']
        worksheet = client.open_by_key(spreadsheet_key).worksheet(sheet_name)
        
        headers = worksheet.row_values(2)
        header_map = {header: i + 1 for i, header in enumerate(headers)}
        
        # Logika untuk membuat list update
        cells_to_update = []
        for row_number, changes in updates_by_row.items():
            for column_name, new_value in changes.items():
                if column_name in header_map:
                    col_index = header_map[column_name]
                    cell = gspread.Cell(row=row_number, col=col_index, value=new_value)
                    cells_to_update.append(cell)

        if cells_to_update:
            worksheet.update_cells(cells_to_update, value_input_option='USER_ENTERED')
            flash(f"Berhasil memperbarui {len(updates_by_row)} baris data UNSC.", "success")
        else:
            flash("Tidak ada perubahan yang disimpan.", "info")

    except Exception as e:
        flash(f"Gagal mengupdate data: {e}", "error")

    return redirect(request.referrer or url_for('unsc'))

@app.route('/provi')
def provi():
    # Ambil data dari Google Sheet atau buat dummy dulu
    data = [
        {"KATEGORI": "QC CHECK", "STATUS": "BAD", "JUMLAH": 3},
        {"KATEGORI": "ACTUAL KENDALA", "STATUS": "BAD", "JUMLAH": 5},
        {"KATEGORI": "CLEANLINESS", "STATUS": "GOOD", "JUMLAH": 4},
    ]
    data2 = [
        {"KATEGORI": "QC CHECK", "STATUS": "BAD", "JUMLAH": 2},
        {"KATEGORI": "ACTUAL KENDALA", "STATUS": "GOOD", "JUMLAH": 3},
        {"KATEGORI": "CLEANLINESS", "STATUS": "GOOD", "JUMLAH": 5},
    ]
    return render_template('provi.html', tabel1=data, tabel2=data2)

@app.route('/ps_re')
def ps_re():
    if 'user' not in session:
        return redirect(url_for('login'))

    try:
        spreadsheet_key = SPREADSHEET_IDS['kendala']
        sheet_name = SHEET_NAMES['kendala']['laporan'] 
        worksheet = client.open_by_key(spreadsheet_key).worksheet(sheet_name)
        
        report_data = worksheet.get_all_values()[5:] # Ambil dari baris 6 (indeks 5) ke bawah

        return render_template(
            'ps_re.html',
            timestamp=datetime.now().strftime('%d/%m/%Y %H:%M:%S'),
            
            # Kirim data mentah langsung ke template
            report_data=report_data
        )

    except Exception as e:
        flash(f"Gagal memuat laporan PS RE: {e}", "error")
        return render_template('ps_re.html', error=str(e))

@app.route('/datel')
def datel():
    if 'user' not in session:
        return redirect(url_for('login'))
    return render_template("datel.html", user=session['user'])

@app.route('/move-to-unsc', methods=['POST'])
def api_move_to_unsc():

    app.logger.info("Menerima permintaan pindah ke UNSC...")
    result = move_kendala_to_unsc()
    
    if result['status'] == 'success':
        return jsonify(result), 200
    else:
        return jsonify(result), 500

@app.route('/verifikasi_odp_full', methods=['GET'])
def verifikasi_odp_full():
    try:
        # Ambil data dari Google Sheet
        header, data = get_sheet_data()
        if not header or not data:
            flash("Tidak ada data dari Google Sheet.", "error")
            return render_template('verifikasi_odp_full.html', header=[], data=[])

        # Buat DataFrame dari hasil sheet
        df = pd.DataFrame(data, columns=header)

        #  Buat daftar dropdown berdasarkan seluruh data 
        witels_all = sorted(df['WITEL'].dropna().unique()) if 'WITEL' in df else []
        datels_all = sorted(df['DATEL'].dropna().unique()) if 'DATEL' in df else []
        stos_all = sorted(df['STO'].dropna().unique()) if 'STO' in df else []
        periodes_all = sorted(df['PERIODE'].dropna().unique()) if 'PERIODE' in df else []   # ← ambil dari kolom PERIODE
        jenis_all = sorted(df['JENIS TRANSAKSI'].dropna().unique()) if 'JENIS TRANSAKSI' in df else []
        status_all = sorted(df['STATUS'].dropna().unique()) if 'STATUS' in df else []

        # Ambil parameter filter dari URL 
        witel_filter = request.args.get('witel', '')
        datel_filter = request.args.get('datel', '')
        sto_filter = request.args.get('sto', '')
        periode_filter = request.args.get('periode', '')
        jenis_filter = request.args.get('jenis', '')
        status_filter = request.args.get('status', '')

        # Terapkan filter sesuai pilihan user 
        if witel_filter and 'WITEL' in df:
            df = df[df['WITEL'] == witel_filter]
        if datel_filter and 'DATEL' in df:
            df = df[df['DATEL'] == datel_filter]
        if sto_filter and 'STO' in df:
            df = df[df['STO'] == sto_filter]
        if periode_filter and 'PERIODE' in df:
            df = df[df['PERIODE'] == periode_filter]
        if jenis_filter and 'JENIS TRANSAKSI' in df:
            df = df[df['JENIS TRANSAKSI'] == jenis_filter]
        if status_filter and 'STATUS' in df:
            df = df[df['STATUS'] == status_filter]

        # Kirim data dan pilihan ke template
        return render_template(
            'verifikasi_odp_full.html',
            header=header,
            data=df.values.tolist(),
            witels=witels_all,
            datels=datels_all,
            stos=stos_all,
            periodes=periodes_all,
            jenis_transaksi=jenis_all,
            statuses=status_all,
            selected={
                'witel': witel_filter,
                'datel': datel_filter,
                'sto': sto_filter,
                'periode': periode_filter,
                'jenis': jenis_filter,
                'status': status_filter
            }
        )

    except Exception as e:
        flash(f"Gagal memuat data: {e}", "error")
        return render_template('verifikasi_odp_full.html', header=[], data=[])

@app.route('/summary')
def summary():
    """
    Halaman Summary — menampilkan tujuh tabel dari RECAP REPORT
    """
    try:
        (
            header1, data1,
            header2, data2,
            header3, data3,
            header4, data4,
            header5, data5,
            header6, data6,
            header7, data7
        ) = get_summary_data()

        # Flash error jika tabel tidak ditemukan
        for i, (h, d) in enumerate([
            (header1, data1),
            (header2, data2),
            (header3, data3),
            (header4, data4),
            (header5, data5),
            (header6, data6),
            (header7, data7)
        ], start=1):
            if not h or not d:
                flash(f"Tabel {i} tidak ditemukan di Google Sheet.", "error")

        return render_template(
            'summary.html',
            header1=header1, data1=data1,
            header2=header2, data2=data2,
            header3=header3, data3=data3,
            header4=header4, data4=data4,
            header5=header5, data5=data5,
            header6=header6, data6=data6,
            header7=header7, data7=data7
        )

    except Exception as e:
        flash(f"Gagal memuat data summary: {e}", "error")
        return render_template(
            'summary.html',
            header1=[], data1=[],
            header2=[], data2=[],
            header3=[], data3=[],
            header4=[], data4=[],
            header5=[], data5=[],
            header6=[], data6=[],
            header7=[], data7=[]
        )

@app.route('/tati')
def tati():
    """
    Halaman Laporan TATI — menampilkan dua tabel dari sheet 'TATI'
    """
    try:
        header1, data1, header2, data2 = get_tati_data()

        if not header1 or not data1:
            flash("Tabel TATI (B2:O10) tidak ditemukan atau kosong di Google Sheet.", "error")
        if not header2 or not data2:
            flash("Tabel TATI2 (R2:AX10) tidak ditemukan atau kosong di Google Sheet.", "error")

        return render_template(
            'tati.html',
            header1=header1, data1=data1,
            header2=header2, data2=data2
        )

    except Exception as e:
        flash(f"Gagal memuat data TATI: {e}", "error")
        return render_template(
            'tati.html',
            header1=[], data1=[],
            header2=[], data2=[]
        )

@app.route('/lapvalidasiodp')
def lapvalidasiodp():
    """
    Halaman Laporan Validasi ODP — menampilkan empat tabel dari sheet 'LAP VALIDASI ODP'
    """
    try:
        (
            header1, data1,
            header2, data2,
            header3, data3,
            header4, data4
        ) = get_lapvalidasiodp_data()

        # Validasi data
        if not header1 or not data1:
            flash("Tabel 1 (O5:S20) tidak ditemukan atau kosong di Google Sheet.", "error")
        if not header2 or not data2:
            flash("Tabel 2 (V5:V33) tidak ditemukan atau kosong di Google Sheet.", "error")
        if not header3 or not data3:
            flash("Tabel 3 (Z5:AD26) tidak ditemukan atau kosong di Google Sheet.", "error")
        if not header4 or not data4:
            flash("Tabel 4 (AF5:AF26) tidak ditemukan atau kosong di Google Sheet.", "error")

        return render_template(
            'lapvalidasiodp.html',
            header1=header1, data1=data1,
            header2=header2, data2=data2,
            header3=header3, data3=data3,
            header4=header4, data4=data4
        )

    except Exception as e:
        flash(f"Gagal memuat data LAP VALIDASI ODP: {e}", "error")
        return render_template(
            'lapvalidasiodp.html',
            header1=[], data1=[],
            header2=[], data2=[],
            header3=[], data3=[],
            header4=[], data4=[]
        )

@app.route('/newsummarykendala')
def newsummarykendala():
    """
    Halaman laporan NEW SUMMARY dengan 8 tabel
    """
    try:
        (
            header1, data1,
            header2, data2,
            header3, data3,
            header4, data4,
            header5, data5,
            header6, data6,
            header7, data7,
            header8, data8
        ) = get_newsummarykendala_data()

        if not header1 and not header2:
            flash("Data NEW SUMMARY kosong atau tidak ditemukan.", "error")

        return render_template(
            'newsummarykendala.html',
            header1=header1, data1=data1,
            header2=header2, data2=data2,
            header3=header3, data3=data3,
            header4=header4, data4=data4,
            header5=header5, data5=data5,
            header6=header6, data6=data6,
            header7=header7, data7=data7,
            header8=header8, data8=data8
        )

    except Exception as e:
        flash(f"Gagal memuat data NEW SUMMARY: {e}", "error")
        return render_template(
            'newsummarykendala.html',
            header1=[], data1=[],
            header2=[], data2=[],
            header3=[], data3=[],
            header4=[], data4=[],
            header5=[], data5=[],
            header6=[], data6=[],
            header7=[], data7=[],
            header8=[], data8=[]
        )

def get_psretti_data():
    """
    Mengambil dua tabel dari sheet 'PS RE & TTI'
    - Tabel1: range C3:M13
    - Tabel2: range R6:W14
    """
    try:
        spreadsheet_key = SPREADSHEET_IDS['PSRE'] 
        sheet_name = 'PS RE & TTI'                 

        sh = client.open_by_key(spreadsheet_key)
        worksheet = sh.worksheet(sheet_name)

        # Ambil data dari kedua range (sesuaikan jika berbeda)
        data1 = worksheet.get("C3:M13")  
        data2 = worksheet.get("R6:W14")

        # Debug prints
        print("Raw data C3:M13:", data1)
        print("Raw data R6:W14:", data2)

        # Helper parsing tabel (mengembalikan header + rows)
        def parse_table(data):
            if not data:
                return [], []
            max_cols = max(len(row) for row in data)
            header = data[0]
            rows = [row + [""] * (max_cols - len(row)) for row in data[1:]]
            return header, rows

        header1, rows1 = parse_table(data1)
        header2, rows2 = parse_table(data2)

        return header1, rows1, header2, rows2

    except Exception as e:
        print(f"Gagal mengambil data PS RE & TTI: {e}")
        return [], [], [], []

@app.route('/psretti')
def psretti():
    """
    Halaman Laporan PS RE & TTI — menampilkan dua tabel dari sheet 'PS RE & TTI'
    """
    try:
        header1, data1, header2, data2 = get_psretti_data()

        if not header1 or not data1:
            flash("Tabel PS RE & TTI (C3:M13) tidak ditemukan atau kosong di Google Sheet.", "warning")
        if not header2 or not data2:
            flash("Tabel PS RE & TTI (R6:W14) tidak ditemukan atau kosong di Google Sheet.", "warning")

        return render_template(
            'psretti.html',
            header1=header1, data1=data1,
            header2=header2, data2=data2
        )

    except Exception as e:
        flash(f"Gagal memuat data PS RE & TTI: {e}", "error")
        return render_template(
            'psretti.html',
            header1=[], data1=[],
            header2=[], data2=[]
        )
    
def get_wokendala_data():
    """
    Mengambil dua tabel dari sheet 'WO KENDALA'
    - Tabel1: range K24:R59
    - Tabel2: range T23:AL59
    """
    try:
        spreadsheet_key = SPREADSHEET_IDS['PSRE']
        sheet_name = 'WO KENDALA'   

        sh = client.open_by_key(spreadsheet_key)
        worksheet = sh.worksheet(sheet_name)

        # Ambil dua blok data
        data1 = worksheet.get("K24:R59")
        data2 = worksheet.get("T23:AL59")

        # Debug prints untuk memantau hasil
        print("Raw data K24:R59:", data1)
        print("Raw data T23:AL59:", data2)

        # Fungsi bantu untuk parsing data menjadi header + isi
        def parse_table(data):
            if not data:
                return [], []
            max_cols = max(len(row) for row in data)
            header = data[0]
            rows = [row + [""] * (max_cols - len(row)) for row in data[1:]]
            return header, rows

        header1, rows1 = parse_table(data1)
        header2, rows2 = parse_table(data2)

        return header1, rows1, header2, rows2

    except Exception as e:
        print(f"Gagal mengambil data WO KENDALA: {e}")
        return [], [], [], []

@app.route('/wokendala')
def wokendala():
    """
    Halaman Laporan WO KENDALA — menampilkan dua tabel dari sheet 'WO KENDALA'
    """
    try:
        header1, data1, header2, data2 = get_wokendala_data()

        if not header1 or not data1:
            flash("Tabel WO KENDALA (K24:R59) tidak ditemukan atau kosong di Google Sheet.", "warning")
        if not header2 or not data2:
            flash("Tabel WO KENDALA (T23:AL59) tidak ditemukan atau kosong di Google Sheet.", "warning")

        return render_template(
            'wokendala.html',
            header1=header1, data1=data1,
            header2=header2, data2=data2
        )

    except Exception as e:
        flash(f"Gagal memuat data WO KENDALA: {e}", "error")
        return render_template(
            'wokendala.html',
            header1=[], data1=[],
            header2=[], data2=[]
        )

if __name__ == '__main__':
    app.run(host='0.0.0.0', port=5000, debug=True)