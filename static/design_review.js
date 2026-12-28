document.addEventListener('DOMContentLoaded', () => {
    const form = document.getElementById('design-form');
    const submitBtn = document.getElementById('submit-btn');
    const btnText = document.getElementById('btn-text');
    const spinner = document.getElementById('spinner');
    const progressSection = document.getElementById('progress-section');

    // 파일 입력박스 연동
    const fileInputs = [
        { id: 'file-report', nameId: 'name-report', boxId: 'box-report' },
        { id: 'file-estimate', nameId: 'name-estimate', boxId: 'box-estimate' },
        { id: 'file-quantity', nameId: 'name-quantity', boxId: 'box-quantity' },
        { id: 'file-drawing', nameId: 'name-drawing', boxId: 'box-drawing' }
    ];

    fileInputs.forEach(item => {
        const input = document.getElementById(item.id);
        const nameDisplay = document.getElementById(item.nameId);
        const box = document.getElementById(item.boxId);

        if (input) {
            input.addEventListener('change', (e) => {
                // 옛 엑셀(.xls)은 읽지 못하므로 고르는 즉시 알리고 선택을 비운다
                const oldExcel = Array.from(e.target.files).filter(f => /\.xls$/i.test(f.name)).map(f => f.name);
                if (oldExcel.length > 0) {
                    alert('옛 엑셀(.xls) 파일은 읽을 수 없습니다.\n' + oldExcel.join('\n') + '\n\n엑셀에서 열어 [다른 이름으로 저장] → [Excel 통합 문서(*.xlsx)]로 저장한 뒤 다시 골라 주세요.\n(이 칸에서 고른 파일은 모두 선택이 취소됩니다)');
                    e.target.value = '';
                }
                if (e.target.files.length > 0) {
                    if (e.target.files.length === 1) {
                        const file = e.target.files[0];
                        nameDisplay.textContent = `✔ ${file.name} (${(file.size / 1024 / 1024).toFixed(2)} MB)`;
                    } else {
                        let totalSize = 0;
                        for(let i=0; i<e.target.files.length; i++) {
                            totalSize += e.target.files[i].size;
                        }
                        nameDisplay.textContent = `✔ ${e.target.files.length}개 파일 선택됨 (${(totalSize / 1024 / 1024).toFixed(2)} MB)`;
                    }
                    box.classList.add('has-file');
                } else {
                    nameDisplay.textContent = '';
                    box.classList.remove('has-file');
                }
            });
        }
    });

    if (form) {
        form.addEventListener('submit', async (e) => {
            e.preventDefault();

            const projectName = document.getElementById('project-name').value.trim();
            const projectDomain = document.getElementById('project-domain').value;
            const additionalNotes = document.getElementById('additional-notes').value.trim();

            // 체크박스 모드 수집
            const checkedModes = Array.from(document.querySelectorAll('input[name="review-mode"]:checked'))
                                     .map(cb => cb.value);

            // 파일 묶음 가져오기
            const reportFiles = document.getElementById('file-report').files;
            const estimateFiles = document.getElementById('file-estimate').files;
            const quantityFiles = document.getElementById('file-quantity').files;
            const drawingFiles = document.getElementById('file-drawing').files;

            if (reportFiles.length === 0 && estimateFiles.length === 0 && quantityFiles.length === 0 && drawingFiles.length === 0 && !additionalNotes) {
                alert('💡 설계보고서, 내역서, 물량산출서, 도면 중 하나 이상을 첨부하거나 추가 질의를 입력해주세요!');
                return;
            }

            const formData = new FormData();
            formData.append('projectName', projectName);
            formData.append('projectDomain', projectDomain);
            formData.append('reviewModes', JSON.stringify(checkedModes));
            formData.append('additionalNotes', additionalNotes);

            for (let i = 0; i < reportFiles.length; i++) {
                formData.append('file_report', reportFiles[i]);
            }
            for (let i = 0; i < estimateFiles.length; i++) {
                formData.append('file_estimate', estimateFiles[i]);
            }
            for (let i = 0; i < quantityFiles.length; i++) {
                formData.append('file_quantity', quantityFiles[i]);
            }
            for (let i = 0; i < drawingFiles.length; i++) {
                formData.append('file_drawing', drawingFiles[i]);
            }

            // UI 변경 (로딩 상태)
            submitBtn.disabled = true;
            btnText.textContent = 'KCSC MCP 및 듀얼 엔진 분석 진행 중...';
            spinner.classList.remove('hidden');
            progressSection.classList.remove('hidden');

            // 스텝 초기화
            const startedAt = Date.now();
            document.getElementById('step-1').className = 'progress-step active';
            document.getElementById('step-2').className = 'progress-step';
            document.getElementById('step-3').className = 'progress-step';
            const nowEl = document.getElementById('stage-now'), timeEl = document.getElementById('stage-time');
            if (nowEl) { nowEl.style.display = 'none'; nowEl.textContent = ''; }
            if (timeEl) { timeEl.style.display = 'none'; }

            // 서버가 보낸 단계 문장 -> 위쪽 세 단계 중 어디인지 + 지금 하는 일 한 줄
            function showStage(text, since) {
                const step = /AI가|인용/.test(text) ? 3 : (/국가건설기준|지침/.test(text) ? 2 : 1);
                for (let i = 1; i <= 3; i++) {
                    const el = document.getElementById('step-' + i);
                    if (el) el.className = 'progress-step' + (i === step ? ' active' : '');
                }
                if (nowEl) { nowEl.style.display = 'flex'; nowEl.textContent = '▶ ' + text; }
                if (timeEl) {
                    const sec = Math.round((Date.now() - since) / 1000);
                    timeEl.style.display = 'flex';
                    timeEl.textContent = `경과 ${Math.floor(sec / 60)}분 ${sec % 60}초 · 이 창을 닫지 말고 기다려 주세요`;
                }
            }

            try {
                // 1. 작업 요청
                const response = await fetch('/api/analyze/design_review', {
                    method: 'POST',
                    body: formData
                });

                if (!response.ok) {
                    const errorText = await response.text();
                    let errMsg = `서버 오류 발생 (상태 코드: ${response.status})`;
                    if (response.status === 413) {
                        errMsg = '파일 용량이 서버 제한을 초과했습니다 (413 Payload Too Large). Cloudtype 등의 서버 설정에서 최대 업로드 용량을 늘려주세요.';
                    } else {
                        try {
                            const errJson = JSON.parse(errorText);
                            if (errJson.message) errMsg = errJson.message;
                        } catch(e) {
                            errMsg += `\n내용: ${errorText.substring(0, 50)}...`;
                        }
                    }
                    throw new Error(errMsg);
                }

                const data = await response.json();
                const jobId = data.jobId;

                // 2. 상태 폴링 (Polling, 2초 간격, 최대 5분 = 150회 시도 후 포기)
                const MAX_POLL_ATTEMPTS = 450;      // 2초 간격 x 450 = 15분(도면 수십 쪽을 두 번씩 읽으면 8분 이상 걸릴 수 있다. 예전 5분 한도는 작은 입력에도 196초가 걸린 실측으로 부족했다)
                let pollCount = 0;
                while (true) {
                    await new Promise(resolve => setTimeout(resolve, 2000));
                    pollCount++;

                    if (pollCount > MAX_POLL_ATTEMPTS) {
                        throw new Error("응답 시간이 너무 오래 걸립니다 (15분 초과). 서버가 지연 중일 수 있으니 잠시 후 다시 시도해주세요.");
                    }

                    const statusRes = await fetch(`/api/analyze/status/${jobId}`);
                    if (!statusRes.ok) {
                        const errText = await statusRes.text();
                        throw new Error(`상태 확인 중 오류 발생 (상태 코드: ${statusRes.status})`);
                    }

                    const statusText = await statusRes.text();
                    let statusData;
                    try {
                        statusData = JSON.parse(statusText);
                    } catch(e) {
                        throw new Error(`서버 응답 파싱 실패: ${statusText.substring(0, 50)}...`);
                    }

                    // 서버가 알려 주는 실제 진행 단계를 보여 준다(예전에는 시간만 보고 단계를 넘겨 실제와 달랐다)
                    if (statusData.status === 'processing' && statusData.stage) {
                        showStage(statusData.stage, startedAt);
                    }

                    if (statusData.status === 'completed') {
                        // 세션 스토리지에 결과 저장 후 보고서 탭 열기
                        sessionStorage.setItem('aiResult', JSON.stringify(statusData.result));
                        sessionStorage.setItem('projectData', JSON.stringify({
                            projectName: projectName,
                            projectDomain: projectDomain,
                            reviewType: 'design_review',
                            reviewModes: checkedModes
                        }));
                        
                        window.open('/report', '_blank');
                        break;
                    } else if (statusData.status === 'error') {
                        throw new Error(statusData.message || '검토 과정에서 오류가 발생했습니다.');
                    }
                }

            } catch (error) {
                console.error(error);
                alert('🚨 분석 실패: ' + error.message);
            } finally {
                submitBtn.disabled = false;
                btnText.textContent = '🚀 AI 기반 설계도서 정밀 교차검증 시작 (KCSC MCP 연동)';
                spinner.classList.add('hidden');
                progressSection.classList.add('hidden');
            }
        });
    }

    // ------------------------------------------------------------------
    // 부처별 실무 지침 문서함 (조회 전용 - 등록/삭제는 Claude Code를 통해서만
    // 이뤄진다. 요청: "저기서 입력하는게 아니라 클로드 코드 여기서 입력하는거고
    // 어떤게 올라가있는지 볼수있게 사이트에서 그렇게 만들자")
    // ------------------------------------------------------------------
    const guidelineList = document.getElementById('guideline-list');

    function escapeHtml(str) {
        const div = document.createElement('div');
        div.textContent = str;
        return div.innerHTML;
    }

    async function loadGuidelines() {
        if (!guidelineList) return;
        try {
            const res = await fetch('/api/guidelines');
            const data = await res.json();
            if (!data.success) {
                guidelineList.innerHTML = '<div class="guideline-empty">지침 목록을 불러오지 못했습니다.</div>';
                return;
            }
            renderGuidelineList(data.data);
        } catch (e) {
            guidelineList.innerHTML = '<div class="guideline-empty">지침 목록을 불러오지 못했습니다.</div>';
        }
    }

    function renderGuidelineList(items) {
        if (!items || items.length === 0) {
            guidelineList.innerHTML = '<div class="guideline-empty">아직 등록된 지침 문서가 없습니다.</div>';
            return;
        }
        guidelineList.innerHTML = items.map(it => `
            <div class="guideline-item">
                <div>📄 ${escapeHtml(it.label)}</div>
                <div class="fname">${escapeHtml(it.filename)} · ${it.char_count.toLocaleString('ko-KR')}자 · ${escapeHtml(it.uploaded_at)}</div>
            </div>
        `).join('');
    }

    loadGuidelines();
});
