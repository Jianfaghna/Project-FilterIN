// LISTENER UTAMA SETELAH HALAMAN SELESAI DIMUAT
document.addEventListener('DOMContentLoaded', function() {

    // --- FUNGSI HIGHLIGHT LINK AKTIF DI SIDEBAR ---
    function highlightActiveLink() {
        const currentPath = window.location.pathname;
        // Cari link di dalam .menu-items
        const navLinks = document.querySelectorAll('.menu-items > .item > a, .menu-items > .item > .submenu-item');
        const submenuLinks = document.querySelectorAll('.submenu a');

        // Reset semua link
        navLinks.forEach(link => link.classList.remove('active'));
        submenuLinks.forEach(link => link.classList.remove('active'));

        // Cek link submenu dulu
        let linkFoundInSubmenu = false;
        submenuLinks.forEach(link => {
            if (link.getAttribute('href') === currentPath) {
                link.classList.add('active'); // Aktifkan link submenu
                const parentLi = link.closest('.item'); // Cari parent .item
                if (parentLi) {
                    parentLi.classList.add('show'); // Tampilkan submenu
                    // Aktifkan juga item parent-nya
                    parentLi.querySelector('.submenu-item').classList.add('active');
                }
                linkFoundInSubmenu = true;
            }
        });

        // Jika tidak ditemukan di submenu, cek link utama
        if (!linkFoundInSubmenu) {
            navLinks.forEach(link => {
                if (link.getAttribute('href') === currentPath) {
                    link.classList.add('active');
                }
            });
        }
    }

    // --- LOGIKA FLASH MESSAGE ---
    const allFlashMessages = document.querySelectorAll('.flash-messages .flash');
    allFlashMessages.forEach((message, index) => {
        const delay = 3000 + (index * 500); // Tampil 3 detik
        setTimeout(() => {
            message.style.opacity = '0';
            message.style.transform = 'translateX(100%)'; // Geser ke kanan
            setTimeout(() => {
                message.remove(); // Hapus elemen
            }, 400); // Waktu animasi
        }, delay);
    });

    // --- LOGIKA KONFIRMASI LOGOUT ---
    // <a href="{{ url_for('logout') }}" id="logout-link">...</a>
    // Dan pastikan Anda memiliki HTML untuk modal di base.html
    const logoutLink = document.querySelector('a[href*="logout"]'); 
    const modalOverlay = document.getElementById('logout-modal-overlay');
    const cancelBtn = document.getElementById('logout-cancel-btn');
    const confirmBtn = document.getElementById('logout-confirm-btn');

    if (logoutLink && modalOverlay && cancelBtn && confirmBtn) {
        const logoutUrl = logoutLink.href;

        logoutLink.addEventListener('click', function(event) {
            event.preventDefault(); // Hentikan navigasi
            modalOverlay.classList.add('show'); // Tampilkan modal
        });

        cancelBtn.addEventListener('click', function() {
            modalOverlay.classList.remove('show'); // Sembunyikan modal
        });

        modalOverlay.addEventListener('click', function(event) {
            if (event.target === modalOverlay) {
                modalOverlay.classList.remove('show'); // Sembunyikan jika klik di luar
            }
        });

        confirmBtn.addEventListener('click', function() {
            window.location.href = logoutUrl; // Lanjutkan logout
        });
    }

    // --- LOGIKA TOMBOL SINKRONISASI BIMA ---
    const syncButton = document.getElementById('syncButton');
    const syncStatus = document.getElementById('syncStatus');

    // Cek apakah tombol ada di halaman ini
    if (syncButton) {
        syncButton.addEventListener('click', () => {
            syncStatus.style.color = 'blue';
            syncStatus.textContent = 'Sedang memproses sinkronisasi, mohon tunggu... 👾';
            syncButton.disabled = true;
            syncButton.textContent = 'Memproses...';

            fetch('/sync-bima', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' }
            })
            .then(response => response.json())
            .then(data => {
                if (data.status === 'success') {
                    syncStatus.style.color = 'green';
                    syncStatus.textContent = 'Sukses! ' + data.message + ' 🌟';
                } else {
                    syncStatus.style.color = 'red';
                    syncStatus.textContent = 'Error: ' + data.message;
                }
            })
            .catch(error => {
                console.error('Error fetching data:', error);
                syncStatus.style.color = 'red';
                syncStatus.textContent = 'Gagal terhubung ke server. Cek konsol (F12) untuk detail.';
            })
            .finally(() => {
                syncButton.disabled = false;
                syncButton.textContent = 'Sinkronkan Data BIMA';
            });
        });
    }

    // --- LOGIKA TOMBOL PINDAH KE UNSC ---
    const moveButton = document.getElementById('moveUnscButton');
    const moveStatus = document.getElementById('moveUnscStatus');

    // Cek apakah tombol ada di halaman ini
    if (moveButton) {
        moveButton.addEventListener('click', () => {
            moveStatus.style.color = 'blue';
            moveStatus.textContent = 'Sedang memproses pemindahan ke UNSC, mohon tunggu... 👾';
            moveButton.disabled = true;
            moveButton.textContent = 'Memproses...';

            fetch('/move-to-unsc', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' }
            })
            .then(response => response.json())
            .then(data => {
                if (data.status === 'success') {
                    moveStatus.style.color = 'green';
                    moveStatus.textContent = 'Sukses! ' + data.message + ' 🌟';
                } else {
                    moveStatus.style.color = 'red';
                    moveStatus.textContent = 'Error: ' + data.message;
                }
            })
            .catch(error => {
                console.error('Error fetching data:', error);
                moveStatus.style.color = 'red';
                moveStatus.textContent = 'Gagal terhubung ke server. Cek konsol (F12) untuk detail.';
            })
            .finally(() => {
                moveButton.disabled = false;
                moveButton.textContent = 'Pindahkan Data ke UNSC';
            });
        });
    }

    // --- LOGIKA SUBMENU ---
    const sidebar = document.querySelector('.sidebar');
    const submenuItems = document.querySelectorAll('.submenu-item');

    // Fungsi untuk menutup semua submenu
    const closeAllSubmenus = (exceptThisOne = null) => {
        document.querySelectorAll('.item.show').forEach(openItem => {
            if (openItem !== exceptThisOne) {
                openItem.classList.remove('show');
            }
        });
    };

    submenuItems.forEach(item => {
        item.addEventListener('click', (event) => {
            event.stopPropagation(); 
            const parentItem = item.parentElement;
            const isAlreadyOpen = parentItem.classList.contains('show');
            
            // Tutup semua submenu 
            closeAllSubmenus(parentItem); 
            
            // Toggle submenu yang diklik
            if (!isAlreadyOpen) {
                parentItem.classList.add('show');
            } else {
                parentItem.classList.remove('show'); // Biarkan submenu menutup jika diklik lagi
            }
        });
    });

    // Listener untuk menutup submenu saat klik di luar sidebar
    document.addEventListener('click', (event) => {
        if (sidebar && !sidebar.contains(event.target)) {
            closeAllSubmenus();
        }
    });
    
    
    // --- LOGIKA SAVE BAR ---
    const editableCells = document.querySelectorAll(
        '.editable-table select, .editable-table input[type="text"]'
    );
    const saveBar = document.querySelector('.controls-bar');
    if (saveBar) {
        saveBar.style.display = 'none';
    }

    editableCells.forEach(cell => {
        cell.addEventListener('change', function() {
            const row = cell.closest('tr');
            if (row) {
                row.classList.add('is-dirty');
            }
            if (saveBar) {
                saveBar.style.display = 'block';
            }
        });
    });

    // --- LOGIKA MINIMIZE SIDEBAR ---
    const toggleBtn = document.getElementById('sidebar-toggle');
    const mainContainer = document.getElementById('main-container');

    if (toggleBtn && mainContainer && sidebar) {
        // Cek preferensi pengguna dari localStorage
        if (localStorage.getItem('sidebarCollapsed') === 'true') {
            sidebar.classList.add('collapsed');
            mainContainer.classList.add('collapsed');
        }

        toggleBtn.addEventListener('click', function(event) {
            event.preventDefault(); 
            event.stopPropagation();
                
            sidebar.classList.toggle('collapsed');
            mainContainer.classList.toggle('collapsed');
                
            if (sidebar.classList.contains('collapsed')) {
                localStorage.setItem('sidebarCollapsed', 'true');
                closeAllSubmenus(); 
            } else {
                localStorage.setItem('sidebarCollapsed', 'false');
            }
        });
    }

    // --- LOGIKA FORM UPLOAD ---
    /**
     * Fungsi helper untuk menangani logika upload form.
     * @param {string} formId - ID dari form (cth: 'form-bima')
     * @param {string} inputId - ID dari input file (cth: 'file-bima')
     */
    function setupUploadForm(formId, inputId) {
        const form = document.getElementById(formId);
        const fileInput = document.getElementById(inputId);
        
        if (form && fileInput) {
            const fileNameDisplay = form.querySelector('.upload-filename');
            const errorDisplay = form.querySelector('.upload-error');

            // Tampilkan nama file saat dipilih
            fileInput.addEventListener('change', function() {
                if (fileInput.files.length > 0) {
                    fileNameDisplay.textContent = fileInput.files[0].name;
                    if (errorDisplay) {
                        errorDisplay.style.display = 'none'; // Sembunyikan error jika ada
                    }
                } else {
                    fileNameDisplay.textContent = 'No file chosen';
                }
            });

            // Validasi form saat disubmit
            form.addEventListener('submit', function(event) {
                if (fileInput.files.length === 0) {
                    event.preventDefault(); // Hentikan pengiriman form
                    if (errorDisplay) {
                        errorDisplay.textContent = 'Harap pilih file terlebih dahulu.';
                        errorDisplay.style.display = 'block';
                    }
                } else {
                    if (errorDisplay) {
                        errorDisplay.style.display = 'none';
                    }
                }
            });
        }
    }

    // Terapkan logika ke form di halaman upload (jika ada)
    setupUploadForm('form-bima', 'file-bima');
    setupUploadForm('form-kpro', 'file-kpro');

    // --- MEMANGGIL FUNGSI HIGHLIGHT LINK ---
    highlightActiveLink();

});