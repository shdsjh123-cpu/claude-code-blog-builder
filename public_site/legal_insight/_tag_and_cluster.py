#!/usr/bin/env python3
"""신규 25개 포스트 태깅 + 10 클러스터 수동 구성 (2026-06-08, 비용 0).

메인 Claude(구독) 가 45개 신규 포스트를 읽고 분류한 결과를 DB 에 기록.
태거 API 우회. 클러스터는 변호사 교차 주제로 묶어 미디어 디제스트 품질 확보.
"""
import sqlite3, json
import os
DB = os.path.expanduser(os.getenv("LEGAL_NEWS_DB", "~/automation/blog-db/legal_news.db"))

# post_id -> (primary_category, [keywords])
TAGS = {
    154: ("civil", ["재산명시","압류 우선순위","강제집행","채권 회수","승소 후 집행"]),
    156: ("civil", ["민사 승소 회수","강제집행 절차","재산 추적","재산 은닉","판결 집행"]),
    190: ("civil", ["민사 불출석","자백간주","취하간주","변론기일","소송 절차"]),
    176: ("civil", ["민사재판 불출석","3회 불출석","취하간주","소송 대리","기일 관리"]),
    159: ("inheritance", ["유류분 개정","2026 상속법","형제자매 유류분","기여분","상속 분쟁"]),
    152: ("inheritance", ["유류분 기여분","헌법불합치","파기환송","상속 재심","유류분 반환"]),
    172: ("inheritance", ["유류분 시효","유류분 반환청구","소멸시효","상속 개시","유류분 침해"]),
    182: ("civil", ["명예훼손","단톡방 명예훼손","손해배상","위자료","전파 책임"]),
    170: ("criminal", ["명예훼손 고소","모욕죄","형사 고소","민사 손해배상","온라인 명예훼손"]),
    188: ("family", ["이혼소송 SNS","명예훼손 위자료","상간 소송","위자료 증액","온라인 게시"]),
    181: ("criminal", ["업무상횡령","공금 횡령","형사처벌","횡령 혐의","초기 대응"]),
    174: ("criminal", ["횡령 배임","회사자금 횡령","형사대응","배임죄","수사 대응"]),
    155: ("criminal", ["특경법","항소심 집행유예","1심 실형","양형","피해 회복"]),
    169: ("real_estate", ["분양권 해제","계약 취소","계약 해지","분양 계약","매수인 구제"]),
    189: ("real_estate", ["지식산업센터 분양","분양권 계약해제","시행사 지연","입주 지연","분양 분쟁"]),
    183: ("real_estate", ["토지거래허가","계약 파기","매도자 파기","부동산 계약","이행 청구"]),
    192: ("real_estate", ["전세 공매","공매대행","임차인 보증금","보증금 회수","전세 위기"]),
    187: ("real_estate", ["제소전화해","명도 강제집행","임대차 명도","강제집행 단축","임대인 대응"]),
    157: ("family", ["고액 재산분할","50억 이혼","재산분할 소송","협의이혼","재산 은닉"]),
    171: ("family", ["유책배우자 이혼","이혼청구","파탄주의","예외 인정","혼인 파탄"]),
    168: ("criminal", ["보이스피싱","송금책","사기방조","무혐의","피해자 연루"]),
    158: ("criminal", ["리딩방 사기","투자사기","출금 차단","사기 피해","피해 회복"]),
    191: ("criminal", ["형사 고소","고소 대응","변호사 선임","수사 절차","피의자 방어"]),
    177: ("criminal", ["종업원 처벌","불법영업 단속","적극 가담","형사책임","단속 대응"]),
    178: ("criminal", ["토렌트 저작권","저작권 침해","경찰 조사","합의","형사 고소"]),
}

# (format, topic, [member_post_ids])
CLUSTERS = [
    ("news",    "민사 승소 후 돈 회수 — 압류 우선순위와 집행 절차",        [154, 156]),
    ("news",    "재판 불출석의 무거운 결과 — 자백간주·취하간주",          [190, 176]),
    ("news",    "2026 개정 유류분, 상속 분쟁 지형이 바뀌었다",            [159, 152, 172]),
    ("news",    "온라인 명예훼손, '한 줄'의 책임 — 단톡방·SNS",          [182, 170, 188]),
    ("news",    "회사돈 횡령·배임 혐의, 형사대응의 출발점",               [181, 174, 155]),
    ("compare", "분양권 계약, 취소·해제·해지 어떻게 다른가",              [169, 189, 183]),
    ("faq",     "전세보증금이 위험할 때 — 공매·명도 대응",               [192, 187]),
    ("news",    "이혼, 합의로 끝나지 않을 때 — 고액 재산분할·유책",        [157, 171]),
    ("news",    "사기 피해자가 가해자로 몰리지 않으려면",                 [168, 158]),
    ("faq",     "형사 고소·수사 통보를 받았을 때 첫 대응",               [191, 177, 178]),
]

def main():
    c = sqlite3.connect(DB)
    try:
        # 1) 태깅
        for pid, (cat, kws) in TAGS.items():
            c.execute(
                "UPDATE source_posts SET primary_category=?, secondary_categories=?, "
                "professional_role=?, keywords=?, summary_50char=COALESCE(NULLIF(summary_50char,''), substr(title,1,50)) "
                "WHERE id=?",
                (cat, json.dumps([], ensure_ascii=False), "lawyer",
                 json.dumps(kws, ensure_ascii=False), pid),
            )
        print(f"태깅 완료: {len(TAGS)}개")

        # 2) 클러스터 삽입
        new_ids = []
        for fmt, topic, members in CLUSTERS:
            cur = c.execute(
                "INSERT INTO clusters (format, member_post_ids, topic, similarity_score) "
                "VALUES (?, ?, ?, ?)",
                (fmt, json.dumps(members), topic, 1.0),
            )
            new_ids.append((cur.lastrowid, fmt, topic, members))
        c.commit()
        print("클러스터 생성:")
        for cid, fmt, topic, members in new_ids:
            print(f"  cluster {cid} | {fmt:7} | posts={members} | {topic}")
    finally:
        c.close()

if __name__ == "__main__":
    main()
