from flask import Flask, render_template, request, redirect, session, url_for, flash, jsonify
import gspread
import pymysql
from google.oauth2.service_account import Credentials
import pandas as pd
from datetime import datetime
import re
import traceback
import os  

app = Flask(__name__)
app.secret_key = 'your_secret_key' # Ganti dengan secret key yang aman
app.jinja_env.globals.update(min=min)

#  Nama file untuk menyimpan waktu sync
SYNC_LOG_FILE = 'last_sync_time.txt'

# --- FUNGSI KONEKSI DB MYSQL ---
def get_db_connection():
    db = pymysql.connect(
        host="localhost",
        user="root",
        password="",
        database="user_db",
        cursorclass=pymysql.cursors.DictCursor
    )
    return db

# --- AUTENTIKASI GOOGLE SHEETS ---
SCOPES = ['https://www.googleapis.com/auth/spreadsheets']
creds = Credentials.from_service_account_file('credentials.json', scopes=SCOPES)
client = gspread.authorize(creds)

# --- KONFIGURASI SPREADSHEET ID ---
SPREADSHEET_IDS = {
    'upload': '1XUF1ouXjo7Od5qq9r84lJmgXDhyhgpWuA2NvZNRtgTA',
    'kendala': '1DnTNp95IbLU1Rta3vF-IGk3kvu47WWmHkaxoRPtjWJ8',
    'ODP' : '19g1D9AjCO82_5hHENfPXMpQgt_3ULdFVSZ-o17DOm_I',
    'PSRE' : '16xuf9NuNnHsk_Nv31Ynb7URDSHAo5EKx3atZh5HLguE'
}

# --- KONFIGURASI NAMA SHEET ---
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

# --- HELPER FUNCTIONS ---
def prepare_dataframe_for_sheets(df):
    for col in df.select_dtypes(include=['datetime64[ns]']).columns:
        df[col] = df[col].dt.strftime('%Y-%m-%d')
    df = df.fillna("")
    return df

def map_sto_to_datel(sto):
    sto_datel_map = {
        'GOM': 'KEBUMEN', 'KAK': 'KEBUMEN', 'KBM': 'KEBUMEN', 'KTW': 'KEBUMEN',
        'MGE': 'MAGELANG', 'MTY': 'MAGELANG',
        'SWT': 'MUNTILAN', 'MUN': 'MUNTILAN',
        'PWJ': 'PWREJO', 'KTA': 'PWREJO',
        'TEM': 'TMNGGUNG', 'PRN': 'TMNGGUNG',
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
    try:
        dt = pd.to_datetime(date_obj, errors='coerce')
        if not pd.isna(dt):
            return dt.strftime('%d/%m/%Y')
    except Exception:
        pass
    return str(date_obj)

def clean_headers(headers):
    seen = {}
    new_headers = []
    for i, header in enumerate(headers):
        header = str(header).strip()
        if header == '':
            new_header = f'UNUSED_COLUMN_{i}'
        elif header in seen:
            seen[header] += 1
            new_header = f'{header}_{seen[header]}'
        else:
            seen[header] = 0
            new_header = header
        new_headers.append(new_header)
    return new_headers

#  Fungsi Helper untuk Waktu Sync
def save_last_sync_time():
    """Menyimpan waktu sekarang ke file text"""
    now = datetime.now().strftime("%d/%m/%Y %H:%M") 
    with open(SYNC_LOG_FILE, 'w') as f:
        f.write(now)

def get_last_sync_time():
    """Membaca waktu terakhir sync dari file"""
    if os.path.exists(SYNC_LOG_FILE):
        with open(SYNC_LOG_FILE, 'r') as f:
            return f.read().strip()
    return "Belum ada data"

# --- CORE AUTOMATION LOGIC ---
def sync_bima_to_kendala():
    try:
        kendala_spreadsheet = client.open_by_key(SPREADSHEET_IDS['kendala'])
        bima_sheet = kendala_spreadsheet.worksheet(SHEET_NAMES['kendala']['bima_fresh'])
        kendala_sheet = kendala_spreadsheet.worksheet(SHEET_NAMES['kendala']['kendalamaster'])

        bima_data = bima_sheet.get_all_values()
        kendala_data = kendala_sheet.get_all_values()

        if not bima_data or len(bima_data) < 2:
             return {"status": "success", "message": "Tidak ada data di IMPORT BIMA (FRESH)."}
        
        kendala_headers = [str(h).strip() for h in kendala_data[1]] # Header di baris 2
        
        try:
            order_id_col_idx = kendala_headers.index('ORDER_ID')
        except ValueError:
             return {"status": "error", "message": "Kolom 'ORDER_ID' tidak ditemukan di Baris 2 DB KENDALA."}

        existing_order_map = {}
        for i in range(2, len(kendala_data)): # Data mulai index 2 (Baris 3)
            if len(kendala_data[i]) > order_id_col_idx:
                oid = str(kendala_data[i][order_id_col_idx]).strip()
                if oid:
                    existing_order_map[oid] = i + 1 

        bima_headers = [str(h).strip() for h in bima_data[0]]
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

        updates = []
        appends = []

        for row in bima_data[1:]:
            if len(row) <= max(bi_wonum, bi_orderid, bi_deviceid, bi_sto, bi_status, bi_suberror, bi_memo, bi_odate, bi_udate):
                continue
            order_id = str(row[bi_orderid]).strip()
            if not order_id: continue

            new_values = [
                row[bi_wonum], order_id, row[bi_deviceid], row[bi_sto],
                map_sto_to_datel(row[bi_sto]), handle_status_resume(row[bi_status]),
                str(row[bi_suberror]).upper(), row[bi_memo],
                format_date_for_sheets(row[bi_odate]), format_date_for_sheets(row[bi_udate])
            ]

            if order_id in existing_order_map:
                row_num = existing_order_map[order_id]
                range_a1 = f"B{row_num}:K{row_num}"
                updates.append({'range': range_a1, 'values': [new_values]})
            else:
                appends.append([''] + new_values)

        if updates:
            kendala_sheet.batch_update(updates, value_input_option='USER_ENTERED')
        
        if appends:
            kendala_sheet.add_rows(len(appends))
            append_updates = []
            next_row_num = len(kendala_data) + 1
            for i, row_to_append in enumerate(appends):
                current_new_row = next_row_num + i
                range_a1 = f"A{current_new_row}:K{current_new_row}"
                append_updates.append({'range': range_a1, 'values': [row_to_append]})
            if append_updates:
                kendala_sheet.batch_update(append_updates, value_input_option='USER_ENTERED')

        #  Simpan waktu jika sukses
        save_last_sync_time()

        return {"status": "success", "message": f"Sukses! Update: {len(updates)}, Tambah: {len(appends)}"}

    except Exception as e:
        traceback.print_exc()
        return {"status": "error", "message": str(e)}

def move_kendala_to_unsc():
    try:
        kendala_spreadsheet = client.open_by_key(SPREADSHEET_IDS['kendala'])
        kendala_sheet = kendala_spreadsheet.worksheet(SHEET_NAMES['kendala']['kendalamaster'])
        unsc_sheet = kendala_spreadsheet.worksheet(SHEET_NAMES['kendala']['unsc'])

        kendala_values = kendala_sheet.get_all_values()
        if len(kendala_values) < 3:
            return {"status": "success", "message": "DB KENDALA kosong."}

        kendala_headers = clean_headers(kendala_values[1])
        kendala_df = pd.DataFrame(kendala_values[2:], columns=kendala_headers)

        feedback_col = 'FEEDBACK ASO'
        cek_db_col = 'CEK DB UNSC'

        if feedback_col not in kendala_df.columns or cek_db_col not in kendala_df.columns:
            return {"status": "error", "message": "Kolom filter tidak ditemukan."}

        mask = (kendala_df[feedback_col].str.strip() == 'VERIVIKASI UNSC') & \
               (kendala_df[cek_db_col].str.strip() == 'BELUM ADA')
        df_to_move = kendala_df[mask].copy()

        if df_to_move.empty:
            return {"status": "success", "message": "Tidak ada data untuk dipindah."}

        cols_to_copy_indices = list(range(2, 10)) 
        cols_to_copy_names = [kendala_headers[i] for i in cols_to_copy_indices]
        
        data_to_move = df_to_move[cols_to_copy_names]
        data_to_move.insert(0, 'EMPTY_COL_FOR_A', '')
        values_to_append = data_to_move.values.tolist()

        unsc_col_b_values = unsc_sheet.col_values(2)
        start_row = len(unsc_col_b_values) + 1
        if start_row < 3: start_row = 3
        
        num_rows_to_add = len(values_to_append)
        current_grid_max_row = unsc_sheet.row_count
        if start_row + num_rows_to_add > current_grid_max_row:
            unsc_sheet.add_rows((start_row + num_rows_to_add) - current_grid_max_row)

        range_to_write = f"A{start_row}:I{start_row + num_rows_to_add - 1}"
        unsc_sheet.update(range_to_write, values_to_append, value_input_option='USER_ENTERED')

        return {"status": "success", "message": f"Sukses! {len(df_to_move)} data dipindahkan."}

    except Exception as e:
        traceback.print_exc()
        return {"status": "error", "message": str(e)}


# --- [UPDATE FINAL] FUNGSI RUMUS (TANPA KOLOM VIRTUAL) ---
def hitung_rumus_otomatis(df):
    # 1. NORMALISASI HEADER
    df.columns = df.columns.str.strip().str.upper()

    # 2. KONVERSI TANGGAL
    for col in ['ORDER_DATE', 'LAST_UPDATED_DATE', 'TGL_UPDATE_STATUS']:
        if col in df.columns:
            df[col + '_DT'] = pd.to_datetime(df[col], dayfirst=True, errors='coerce')
    
    now = datetime.now()

    # --- STATUS ACTIVE/INACTIVE ---
    def get_status_active(row):
        # Cek Manual Hybrid
        current_val = str(row.get('IS_ACTIVE_KENDALA', '')).strip().upper()
        if current_val in ['ACTIVE', 'INACTIVE']:
            return current_val
        
        # Cek Keyword jika kosong
        status_text = str(row.get('STATUS_RESUME', '')) + " " + str(row.get('FEEDBACK ASO', '')) + " " + str(row.get('ACTUAL KENDALA', ''))
        status_upper = status_text.upper()
        keywords_done = ['PS COMPLETED', 'DONE', 'CANCEL', 'REVOKE', 'COMPLETED PS', 'MATI LISTRIK']
        
        if any(word in status_upper for word in keywords_done):
            return "INACTIVE"
        return "ACTIVE"

    df['IS_ACTIVE_KENDALA'] = df.apply(get_status_active, axis=1)

    # --- RUMUS 1: LAMA WO (MENGHASILKAN ANGKA) ---
    # Kita biarkan ini ANGKA agar informatif dan bisa dihitung
    def hitung_lama(row):
        start_date = row.get('ORDER_DATE_DT', pd.NaT)
        if pd.isna(start_date): return 0

        if row['IS_ACTIVE_KENDALA'] == 'INACTIVE':
            end_date = row.get('LAST_UPDATED_DATE_DT', pd.NaT)
            if pd.isna(end_date):
                end_date = row.get('TGL_UPDATE_STATUS_DT', pd.NaT)
            if pd.isna(end_date):
                end_date = now
        else:
            end_date = now

        delta = end_date - start_date
        return delta.days if delta.days >= 0 else 0

    df['LAMA WO'] = df.apply(hitung_lama, axis=1)

    # --- RUMUS 2: UMUR KENDALA (Logika A-G: Terlengkap) ---
    def hitung_umur_aging(days):
        if days > 31: return "G. >1 BULAN"
        elif days >= 22: return "F. >3 MINGGU"
        elif days >= 14: return "E. >2 MINGGU"
        elif days > 6: return "D. >1 MINGGU" 
        elif days >= 4: return "C. >3 HARI"
        elif days > 0: return "B. 1 - 3 HARI"
        else: return "A. <1 HARI"

    df['UMUR KENDALA'] = df['LAMA WO'].apply(hitung_umur_aging)
    
    # --- RUMUS 3: VALIDASI AKHIR (IS_ACTIVE) ---
    def validasi_active_akhir(row):
        if row['IS_ACTIVE_KENDALA'] == 'INACTIVE': return 'INACTIVE'
        # Jika > 180 Hari, paksa jadi INACTIVE (Best Practice Audit)
        try:
            if int(row['LAMA WO']) > 180: return 'INACTIVE'
        except: pass
        return 'ACTIVE'

    df['IS_ACTIVE_KENDALA'] = df.apply(validasi_active_akhir, axis=1)

    return df


# --- API UNTUK UPDATE OTOMATIS (REAL-TIME) ---
@app.route('/api/kendala_data')
def api_kendala_data():
    if 'user' not in session:
        return jsonify({'error': 'Unauthorized'}), 401

    filter_sto = request.args.get('sto', '')
    filter_status = request.args.get('status', '')
    filter_feedback = request.args.get('feedback', '')
    search_query = request.args.get('search', '').strip().lower()
    current_page = request.args.get('p', 1, type=int)
    per_page = 100 

    try:
        spreadsheet_key = SPREADSHEET_IDS['kendala']
        sheet_name = SHEET_NAMES['kendala']['kendalamaster']
        sh = client.open_by_key(spreadsheet_key)
        worksheet = sh.worksheet(sheet_name)
        all_data = worksheet.get_all_values()
        
        if not all_data or len(all_data) < 4:
            return jsonify({'data': []})

        header = [str(h).strip() for h in all_data[1]]
        raw_rows = all_data[2:] 
        
        df = pd.DataFrame(raw_rows, columns=header)
        df.columns = df.columns.str.strip()
        df = hitung_rumus_otomatis(df)

        if filter_sto and 'STO' in df.columns:
            df = df[df['STO'] == filter_sto]
        if filter_status:
            col_status = 'STATUS' if 'STATUS' in df.columns else 'STATUS_RESUME'
            if col_status in df.columns:
                df = df[df[col_status] == filter_status]
        if filter_feedback and 'FEEDBACK ASO' in df.columns:
            df = df[df['FEEDBACK ASO'] == filter_feedback]
        if search_query:
            mask = pd.Series(False, index=df.index)
            cols_to_search = ['WONUM', 'ORDER_ID', 'DEVICE_ID']
            for col in cols_to_search:
                if col in df.columns:
                    mask |= df[col].astype(str).str.lower().str.contains(search_query, na=False)
            df = df[mask]

        start_index = (current_page - 1) * per_page
        end_index = start_index + per_page
        
        df_page = df.iloc[start_index:end_index].fillna("")
        
        return jsonify({
            'data': df_page.values.tolist(),
            'start_index': start_index 
        })

    except Exception as e:
        return jsonify({'error': str(e)}), 500
   
   
    
    # --- API UNTUK AUTO-UPDATE UNSC (REAL-TIME) ---
@app.route('/api/unsc_data')
def api_unsc_data():
    if 'user' not in session:
        return jsonify({'error': 'Unauthorized'}), 401

    # Ambil parameter filter UNSC
    filter_sto = request.args.get('sto', '')
    filter_status = request.args.get('status', '')
    filter_validasi = request.args.get('validasi', '')
    search_query = request.args.get('search', '').strip().lower()
    current_page = request.args.get('p', 1, type=int)
    per_page = 100

    try:
        # Buka Spreadsheet UNSC
        spreadsheet_key = SPREADSHEET_IDS['kendala']
        sheet_name = SHEET_NAMES['kendala']['unsc']
        worksheet = client.open_by_key(spreadsheet_key).worksheet(sheet_name)
        
        all_data = worksheet.get_all_values()
        if not all_data or len(all_data) < 2:
            return jsonify({'data': []})

        header = [str(h).strip() for h in all_data[1]]
        raw_rows = all_data[2:]
        
        df = pd.DataFrame(raw_rows, columns=header)
        df.columns = df.columns.str.strip()

        # Logika Filter yang SAMA dengan route /unsc
        if filter_sto and 'STO' in df.columns:
            df = df[df['STO'] == filter_sto]
        
        col_status = next((c for c in df.columns if 'STATUS' in c), None)
        if filter_status and col_status:
            df = df[df[col_status] == filter_status]

        col_validasi = next((c for c in df.columns if 'VALIDASI' in c), None)
        if filter_validasi and col_validasi:
            df = df[df[col_validasi] == filter_validasi]

        if search_query:
            mask = pd.Series(False, index=df.index)
            for col in ['ORDER_ID', 'DEVICE_ID', 'NAMA SALESFORCE', 'STO']:
                if col in df.columns:
                    mask |= df[col].astype(str).str.lower().str.contains(search_query, na=False)
            df = df[mask]

        # Pagination
        start_index = (current_page - 1) * per_page
        end_index = start_index + per_page
        df_page = df.iloc[start_index:end_index].fillna("")

        return jsonify({
            'data': df_page.values.tolist(),
            'start_index': start_index
        })

    except Exception as e:
        return jsonify({'error': str(e)}), 500



# --- ROUTE HANDLERS ---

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
    
    filter_sto = request.args.get('sto', '')
    filter_status = request.args.get('status', '')
    filter_feedback = request.args.get('feedback', '')
    search_query = request.args.get('search', '').strip().lower()

    try:
        current_page = request.args.get('p', 1, type=int)
        per_page = 100 

        spreadsheet_key = SPREADSHEET_IDS['kendala']
        sheet_name = SHEET_NAMES['kendala']['kendalamaster']
        sh = client.open_by_key(spreadsheet_key)
        worksheet = sh.worksheet(sheet_name)
        all_data = worksheet.get_all_values()
        
        if not all_data or len(all_data) < 4:
            raise ValueError("Tidak ada data di sheet Kendala Master.")

        header = [str(h).strip() for h in all_data[1]] 
        raw_rows = all_data[2:] 
        
        df = pd.DataFrame(raw_rows, columns=header)
        df.columns = df.columns.str.strip()
        df = hitung_rumus_otomatis(df)

        if filter_sto and 'STO' in df.columns:
            df = df[df['STO'] == filter_sto]
        if filter_status:
            col_status = 'STATUS' if 'STATUS' in df.columns else 'STATUS_RESUME'
            if col_status in df.columns:
                df = df[df[col_status] == filter_status]
        if filter_feedback and 'FEEDBACK ASO' in df.columns:
            df = df[df['FEEDBACK ASO'] == filter_feedback]
        if search_query:
            mask = pd.Series(False, index=df.index)
            cols_to_search = ['WONUM', 'ORDER_ID', 'DEVICE_ID']
            for col in cols_to_search:
                if col in df.columns:
                    mask |= df[col].astype(str).str.lower().str.contains(search_query, na=False)
            df = df[mask]

        total_rows = len(df)
        total_pages = (total_rows + per_page - 1) // per_page
        if current_page > total_pages and total_pages > 0: current_page = total_pages
        if current_page < 1: current_page = 1

        start_index = (current_page - 1) * per_page
        end_index = start_index + per_page
        
        df_page = df.iloc[start_index:end_index].fillna("")
        
        data_to_render = df_page.values.tolist()
        header_to_render = header

        options_worksheet = client.open_by_key(SPREADSHEET_IDS['kendala']).worksheet('Options')
        feedback_options = options_worksheet.col_values(2)[1:] 
        actual_options = options_worksheet.col_values(1)[1:]

        pagination = {
            'current_page': current_page, 'total_pages': total_pages,
            'total_rows': total_rows, 'per_page': per_page, 'start_index': start_index,
            'sto': filter_sto, 'status': filter_status, 
            'feedback': filter_feedback, 'search': search_query
        }

    except Exception as e:
        error = f"Gagal memuat data: {e}"
        print(f"Error Kendala Master: {e}")

    return render_template(
        "kendalamaster.html", user=session.get('user'),
        header=header_to_render, data=data_to_render, error=error,
        pagination=pagination, feedback_options=feedback_options, actual_options=actual_options 
    )

@app.route('/update_kendala', methods=['POST'])
def update_kendala():
    if 'user' not in session: return redirect(url_for('login'))

    try:
        updates_by_row = {}
        pattern = re.compile(r'(.+?)\[(\d+)\]')
        for key, value in request.form.items():
            match = pattern.match(key)
            if match:
                column_name = match.group(1)
                row_number = int(match.group(2))
                if row_number not in updates_by_row: updates_by_row[row_number] = {}
                updates_by_row[row_number][column_name] = value

        spreadsheet_key = SPREADSHEET_IDS['kendala']
        sheet_name = SHEET_NAMES['kendala']['kendalamaster']
        worksheet = client.open_by_key(spreadsheet_key).worksheet(sheet_name)
        
        headers = worksheet.row_values(2)
        
        # Menambahkan .strip() agar spasi di header Google Sheet tidak bikin error
        header_map = {str(header).strip(): i + 1 for i, header in enumerate(headers)}

        cells_to_update = []
        for row_number, changes in updates_by_row.items():
            for column_name, new_value in changes.items():
                if column_name in header_map:
                    col_index = header_map[column_name]
                    cell = gspread.Cell(row=row_number, col=col_index, value=new_value)
                    cells_to_update.append(cell)

        if cells_to_update:
            #  try-catch khusus gspread jika ada masalah koneksi sesaat
            try:
                worksheet.update_cells(cells_to_update, value_input_option='USER_ENTERED')
                flash(f"Berhasil memperbarui {len(updates_by_row)} baris data.", "success")
            except Exception as e:
                flash(f"Gagal update ke Google Sheet: {e}", "error")
        else:
            flash("Tidak ada perubahan yang disimpan (Cek apakah nama kolom sesuai?).", "info")

    except Exception as e:
        flash(f"Gagal mengupdate data: {e}", "error")
        print(f"ERROR UPDATE: {e}") # Cek terminal jika masih error
    
    return redirect(request.referrer or url_for('kendala_master'))

@app.route('/unsc')
def unsc():
    if 'user' not in session: return redirect(url_for('login'))
    
    error = None; pagination = {}; data_to_render = []; header_to_render = []
    unsc_status_options = []; unsc_validasi_options = []

    filter_sto = request.args.get('sto', '')
    filter_status = request.args.get('status', '')
    filter_validasi = request.args.get('validasi', '')
    search_query = request.args.get('search', '').strip().lower()

    try:
        current_page = request.args.get('p', 1, type=int)
        per_page = 100

        spreadsheet_key = SPREADSHEET_IDS['kendala']
        sheet_name = SHEET_NAMES['kendala']['unsc'] 
        worksheet = client.open_by_key(spreadsheet_key).worksheet(sheet_name)
        
        all_data = worksheet.get_all_values()
        if not all_data or len(all_data) < 2: raise ValueError("Data UNSC kosong.")

        header = [str(h).strip() for h in all_data[1]]
        raw_rows = all_data[2:]
        
        df = pd.DataFrame(raw_rows, columns=header)
        df.columns = df.columns.str.strip()

        if filter_sto and 'STO' in df.columns: df = df[df['STO'] == filter_sto]
        
        col_status = next((c for c in df.columns if 'STATUS' in c), None)
        if filter_status and col_status: df = df[df[col_status] == filter_status]

        col_validasi = next((c for c in df.columns if 'VALIDASI' in c), None)
        if filter_validasi and col_validasi: df = df[df[col_validasi] == filter_validasi]

        if search_query:
            mask = pd.Series(False, index=df.index)
            for col in ['ORDER_ID', 'DEVICE_ID', 'NAMA SALESFORCE', 'STO']:
                if col in df.columns:
                    mask |= df[col].astype(str).str.lower().str.contains(search_query, na=False)
            df = df[mask]

        total_rows = len(df)
        total_pages = (total_rows + per_page - 1) // per_page
        if current_page > total_pages and total_pages > 0: current_page = total_pages
        if current_page < 1: current_page = 1
            
        start_index = (current_page - 1) * per_page
        end_index = start_index + per_page
        
        df_page = df.iloc[start_index:end_index].fillna("")
        data_to_render = df_page.values.tolist()
        header_to_render = header

        options_worksheet = client.open_by_key(spreadsheet_key).worksheet('Options')
        unsc_status_options = options_worksheet.col_values(3)[1:] 
        unsc_validasi_options = options_worksheet.col_values(4)[1:]

        pagination = {
            'current_page': current_page, 'per_page': per_page,
            'total_rows': total_rows, 'total_pages': total_pages, 'start_index': start_index,
            'sto': filter_sto, 'status': filter_status, 'validasi': filter_validasi, 'search': search_query
        }

    except Exception as e:
        error = str(e)
        print(f"Error UNSC: {e}")

    return render_template('unsc.html', data=data_to_render, header=header_to_render, pagination=pagination, unsc_status_options=unsc_status_options, unsc_validasi_options=unsc_validasi_options, error=error)

@app.route('/update_unsc', methods=['POST'])
def update_unsc():
    if 'user' not in session: return redirect(url_for('login'))
    try:
        updates_by_row = {}
        pattern = re.compile(r'(.+?)\[(\d+)\]')
        for key, value in request.form.items():
            match = pattern.match(key)
            if match:
                column_name = match.group(1)
                row_number = int(match.group(2))
                if row_number not in updates_by_row: updates_by_row[row_number] = {}
                updates_by_row[row_number][column_name] = value

        spreadsheet_key = SPREADSHEET_IDS['kendala']
        sheet_name = SHEET_NAMES['kendala']['unsc']
        worksheet = client.open_by_key(spreadsheet_key).worksheet(sheet_name)
        headers = worksheet.row_values(2)
        header_map = {header: i + 1 for i, header in enumerate(headers)}
        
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

@app.route('/sync-bima', methods=['POST'])
def api_sync_bima():
    result = sync_bima_to_kendala()
    return jsonify(result), (200 if result['status'] == 'success' else 500)

@app.route('/move-to-unsc', methods=['POST'])
def api_move_to_unsc():
    result = move_kendala_to_unsc()
    return jsonify(result), (200 if result['status'] == 'success' else 500)

# --- ROUTES BAWAAN ---
@app.context_processor
def inject_user_to_all_templates():
    if 'user' in session: return dict(user_nama=session['user'].get('nama'))
    return dict()

@app.route('/')
def home(): return redirect(url_for('dashboard')) if 'user' in session else redirect(url_for('login'))

@app.route('/login', methods=['GET', 'POST'])
def login():
    if 'user' in session: return redirect(url_for('dashboard'))
    if request.method == 'POST':
        username = request.form['username']
        password_dari_form = request.form['password']
        db = get_db_connection()
        cursor = db.cursor()
        cursor.execute("SELECT * FROM users WHERE username=%s", (username,))
        user = cursor.fetchone() 
        cursor.close()
        db.close()
        if user and user['password'] == password_dari_form:
            session['user'] = {'nama': user['nama'], 'username': user['username']}
            flash("Login berhasil!", "success")
            return redirect(url_for('dashboard'))
        else:
            flash("Username atau password salah.", "error")
    return render_template("login.html")

@app.route('/logout')
def logout(): session.clear(); return redirect(url_for('login'))

@app.route('/ganti_password', methods=['GET', 'POST'])
def ganti_password():
    if 'user' not in session: return redirect(url_for('login'))
    if request.method == 'POST':
        username = session['user']['username']
        old_password = request.form['old_password']
        new_password = request.form['new_password']
        db = get_db_connection()
        cursor = db.cursor()
        cursor.execute("SELECT password FROM users WHERE username = %s", (username,))
        user = cursor.fetchone()
        if user and user['password'] == old_password:
            cursor.execute("UPDATE users SET password = %s WHERE username = %s", (new_password, username))
            db.commit()
            flash("Password berhasil diganti.", "success")
        else:
            flash("Password lama salah.", "error")
        cursor.close(); db.close()
        return redirect(url_for('ganti_password'))
    return render_template("ganti_password.html")

# --- FUNGSI PEMBANTU UNTUK AMBIL DATA ---
def get_data_master():
    # 1. Koneksi
    gc = gspread.service_account(filename='credentials.json') 
    sh = gc.open_by_key(SPREADSHEET_IDS['kendala']) 
    worksheet = sh.worksheet('DB KENDALA (MASTER)')
    
    # 2. Ambil semua data manual (agar bisa pilih baris header)
    all_data = worksheet.get_all_values()
    
    # 3. Tentukan Header ada di Baris 2 (Index 1)
    header = [str(h).strip() for h in all_data[1]] 
    
    # 4. Ambil data mulai dari Baris 3 (Index 2)
    raw_rows = all_data[2:] 
    
    # 5. Buat DataFrame
    df = pd.DataFrame(raw_rows, columns=header)
    return df

@app.route('/dashboard')
def dashboard():
    if 'user' not in session:
        return redirect(url_for('login'))
    
    # --- LOGIKA TAMBAHAN UNTUK STATISTIK ---
    try:
        # Ambil data
        df = get_data_master() 
        
        # Hitung statistik
        total_order = len(df)
        
        # PERBAIKAN: Gunakan 'FEEDBACK ASO' (SPASI) sesuai Google Sheet
        # Bukan 'FEEDBACK_ASO' (UNDERSCORE)
        total_done = len(df[df['FEEDBACK ASO'] == 'DONE TATI'])
        total_unsc = len(df[df['FEEDBACK ASO'] == 'UNSC'])
        
        # Sisa order
        total_pending = total_order - total_done - total_unsc
        
    except Exception as e:
        print("ERROR DASHBOARD:", e)  
        total_order = 0
        total_done = 0
        total_unsc = 0
        total_pending = 0
    
    # [BARU] Ambil waktu sync terakhir
    last_sync_str = get_last_sync_time()

    return render_template('dashboard.html', 
                           total=total_order, 
                           done=total_done, 
                           unsc=total_unsc, 
                           pending=total_pending,
                           last_sync=last_sync_str, # Kirim ke HTML
                           user=session.get('user'))
    
# --- TAMBAHAN: API UNTUK STATISTIK REAL-TIME ---
@app.route('/api/dashboard_stats')
def api_dashboard_stats():
    if 'user' not in session:
        return jsonify({'error': 'Unauthorized'}), 401
    
    try:
        # Gunakan fungsi yang sama untuk mengambil data
        df = get_data_master()
        
        # Hitung ulang statistik
        total_order = len(df)
        total_done = len(df[df['FEEDBACK ASO'] == 'DONE TATI'])
        total_unsc = len(df[df['FEEDBACK ASO'] == 'UNSC'])
        total_pending = total_order - total_done - total_unsc
        
        # Mengembalikan sebagai JSON
        return jsonify({
            'total': total_order,
            'done': total_done,
            'unsc': total_unsc,
            'pending': total_pending
        })
        
    except Exception as e:
        print(f"Error API Stats: {e}")
        return jsonify({'error': str(e)}), 500
                            
@app.route('/upload')
def upload():
    if 'user' not in session: return redirect(url_for('login'))
    return render_template("upload.html", user=session['user'])

@app.route('/tabel')
def tabel():
    if 'user' not in session: return redirect(url_for('login'))
    kelas = request.args.get('kelas', '04') 
    error = None; data_html = None; pagination = {}
    try:
        current_page = request.args.get('p', 1, type=int)
        per_page = 100 
        spreadsheet_key = SPREADSHEET_IDS['upload']
        sheet_name = SHEET_NAMES['upload'][kelas]
        sh = client.open_by_key(spreadsheet_key)
        worksheet = sh.worksheet(sheet_name)
        all_data = worksheet.get_all_values()
        
        if not all_data: raise ValueError("Tidak ada data.")
        
        # Logika Header (Baris 1 atau 2 tergantung kelas)
        if kelas in ['05', '04']: 
            header = all_data[1] if len(all_data) > 2 else []
            rows = all_data[2:] if len(all_data) > 2 else []
        else: 
            header = all_data[0] if len(all_data) > 1 else []
            rows = all_data[1:] if len(all_data) > 1 else []
            
        if not rows: raise ValueError("Tidak ada baris data.")
        
        total_rows = len(rows)
        start_index = (current_page - 1) * per_page
        end_index = start_index + per_page
        paginated_rows = rows[start_index:end_index]
        
        # Buat DataFrame
        df = pd.DataFrame(paginated_rows, columns=header)

        # --- [FIX DOUBLE NUMBERING] ---
        # Hapus kolom "NO" bawaan dari Google Sheet (jika ada)
        # Agar tidak bentrok dengan "No" yang kita buat di bawah
        cols_to_drop = [col for col in df.columns if str(col).strip().upper() == 'NO']
        if cols_to_drop:
            df.drop(columns=cols_to_drop, inplace=True)
        
        # Membuat list nomor urut: Start Index + 1 s/d jumlah data di halaman ini
        nomor_urut = [start_index + i + 1 for i in range(len(df))]
        
        # Sisipkan kolom 'No' buatan sistem di posisi paling awal (index 0)
        df.insert(0, 'No', nomor_urut)
        
        # Render ke HTML
        data_html = df.to_html(classes='data', index=False, border=0)
        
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
        
    return render_template("tabel.html", data={kelas: data_html}, user=session['user'], kelas=kelas, error=error, pagination=pagination)

@app.route('/filter', methods=['POST'])
def filter_data():
    if 'user' not in session: return redirect(url_for('login'))
    kelas = request.form['kelas']
    file = request.files['file']
    try:
        df = pd.read_excel(file)
        required_cols = ['SC Order No/Track ID/CSRM No', 'CRM Order Type', 'Status']
        if not all(col in df.columns for col in required_cols):
            flash("Kolom wajib tidak lengkap di file!", "error")
            return redirect(url_for('upload'))
        filtered = df[df['SC Order No/Track ID/CSRM No'].astype(str).str.contains('WSA', case=False, na=False) & df['CRM Order Type'].isin(['CREATE', 'MIGRATE']) & (df['Status'] == 'WORKFAIL')]
        cleaned_df = prepare_dataframe_for_sheets(filtered)
        spreadsheet_key = SPREADSHEET_IDS['upload']
        sheet_name = SHEET_NAMES['upload'][kelas]
        worksheet = client.open_by_key(spreadsheet_key).worksheet(sheet_name)
        all_data = worksheet.get_all_values()
        header_row = 1 if kelas == '06' else 2
        old_header = all_data[header_row - 1] if len(all_data) >= header_row else []
        max_update_col_index = gspread.utils.a1_to_rowcol('Z1')[1]
        safe_header = old_header[:max_update_col_index]
        cleaned_df = cleaned_df[[col for col in safe_header if col in cleaned_df.columns]]
        for col in safe_header:
            if col not in cleaned_df.columns: cleaned_df[col] = ''
        cleaned_df = cleaned_df.reindex(columns=safe_header)
        existing_rows = len(all_data)
        worksheet.batch_clear([f"A{header_row + 1}:Z{existing_rows}"])
        if not cleaned_df.empty:
            values = cleaned_df.fillna('').astype(str).values.tolist()
            worksheet.update(f"A{header_row + 1}", values, value_input_option='USER_ENTERED')
        flash("Spreadsheet berhasil diupdate.", "success")
    except Exception as e:
        flash(f"Gagal memfilter: {e}", "error")
    return redirect(url_for('tabel', kelas=kelas))

@app.route('/hapus_kolom', methods=['POST'])
def hapus_kolom():
    if 'user' not in session: return redirect(url_for('login'))
    kelas = request.form['kelas']
    file = request.files.get('file')
    if not file: flash("Tidak ada file.", "error"); return redirect(url_for('upload'))
    filename = file.filename.lower()
    
    try:
        # --- LOGIKA BACA FILE (TERMASUK FIX HTML-EXCEL) ---
        if filename.endswith('.xlsx'):
            df = pd.read_excel(file, engine='openpyxl')
        elif filename.endswith('.xls'):
            file.seek(0)
            first_bytes = file.read(2048).lower()
            file.seek(0)
            if b"<html" in first_bytes or b"<style" in first_bytes or b"<table" in first_bytes:
                try:
                    tables = pd.read_html(file)
                    df = tables[0] if tables else pd.DataFrame()
                except Exception as html_err:
                    print(f"Gagal baca HTML: {html_err}")
                    df = pd.read_excel(file, engine='xlrd')
            else:
                df = pd.read_excel(file, engine='xlrd')
        elif filename.endswith('.csv'):
            df = pd.read_csv(file)
        else:
            flash("Format tidak didukung.", "error"); return redirect(url_for('upload'))
        
        # --- PROSES HAPUS KOLOM ---
        columns_to_delete = ['CRMORDERTYPE', 'REGIONAL LAMA', 'DISTRICT LAMA', 'DATEL LAMA']
        df.drop(columns=[col for col in columns_to_delete if col in df.columns], inplace=True)
        
        spreadsheet_key = SPREADSHEET_IDS['upload']
        sheet_name = SHEET_NAMES['upload'][kelas]
        worksheet = client.open_by_key(spreadsheet_key).worksheet(sheet_name)
        sheet_data = worksheet.get_all_values()
        
        full_header = sheet_data[1] if kelas in ['04', '05'] and len(sheet_data) > 1 else sheet_data[0] if len(sheet_data) > 0 else []
        header_limited = full_header[:56]
        
        seen = set(); safe_header = []
        for col in header_limited:
            if col not in seen: safe_header.append(col); seen.add(col)
            else: safe_header.append(None)
        
        aligned_data = []
        for _, row in df.iterrows():
            aligned_row = []
            for col in safe_header:
                if col is None: aligned_row.append('')
                elif col in df.columns: val = row[col]; aligned_row.append('' if pd.isna(val) else str(val))
                else: aligned_row.append('')
            aligned_data.append(aligned_row)

        existing_rows = len(sheet_data)
        if existing_rows > 2: worksheet.batch_clear([f"A3:BD{existing_rows + 100}"])
        if aligned_data: worksheet.update('A3', aligned_data, value_input_option='USER_ENTERED')
        flash("Data berhasil diupdate.", "success")
        
    except Exception as e:
        flash(f"Gagal: {e}", "error")
        print(f"Error hapus_kolom: {traceback.format_exc()}")
        
    return redirect(url_for('tabel', kelas=kelas))

# --- ROUTE LAPORAN (PLACEHOLDERS) ---
@app.route('/summary')
def summary(): return render_template('summary.html', header1=[], data1=[])
@app.route('/tati')
def tati(): return render_template('tati.html', header1=[], data1=[])
@app.route('/lapvalidasiodp')
def lapvalidasiodp(): return render_template('lapvalidasiodp.html', header1=[], data1=[])
@app.route('/newsummarykendala')
def newsummarykendala(): return render_template('newsummarykendala.html', header1=[], data1=[])
@app.route('/psretti')
def psretti(): return render_template('psretti.html', header1=[], data1=[])
@app.route('/wokendala')
def wokendala(): return render_template('wokendala.html', header1=[], data1=[])
@app.route('/datel')
def datel(): return render_template("datel.html", user=session.get('user'))
@app.route('/verifikasi_odp_full')
def verifikasi_odp_full(): return render_template('verifikasi_odp_full.html', header=[], data=[])

if __name__ == '__main__':
    app.run(host='0.0.0.0', port=5000, debug=True)