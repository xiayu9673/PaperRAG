"""Synthetic native PDF lines only. No repository corpus or network required."""

from unittest import TestCase

from paper_rag.journal_issue import extract_issue
from paper_rag.pdf_layout import Line


def line(text, y=32, x=50, column=0):
    return Line(text, (x, y, x + len(text) * 9, y + 10), 10, 0, baseline=y + 9, column=column)


def page(number, *lines):
    return number, list(lines), 600, 800


class JournalIssueTests(TestCase):
    def test_alternating_header_and_full_width_decimal(self):
        result = extract_issue([
            page(1, line("社会学研究中的测量", 80), line("若干年前的回顾", 210)),
            page(2, line("专题研究"), line("2020 年第 3 期见相关综述", 90)),
            page(3, line("社会学研究"), line("２０３１． ０５", 36, 500)),
        ])
        self.assertEqual(result["venue"], "社会学研究")
        self.assertEqual(result["year"], "2031")
        self.assertEqual(result["issue"], "5")
        self.assertIn("第3页", result["provenance"]["year"])
        self.assertEqual(result["conflicts"], {})

    def test_stacked_header_without_a_first_page_imprint(self):
        result = extract_issue([
            page(1, line("DOI: 10.19744/j.cnki.11-1235/f.2032.099")),
            page(2, line("《管理世界》"), line("2032 年第 01 期", 50)),
            page(19, line("《管理世界》"), line("2032 年第 1 期", 50)),
        ], "10.19744/j.cnki.11-1235/f.2032.099")
        self.assertEqual(result["venue"], "管理世界")
        self.assertEqual(result["issue"], "1")
        self.assertIn("页眉", result["provenance"]["venue"])
        self.assertEqual(result["conflicts"], {})

    def test_split_journal_footer_and_total_number(self):
        result = extract_issue([
            page(1, line("中国行政管理"), line("2031年第8期", 755),
                 line("总", 755, 200), line("第630期", 755, 212)),
        ])
        self.assertEqual(result["issue"], "8")
        self.assertEqual(result["total_issue"], "630")
        self.assertIn("页脚", result["provenance"]["issue"])
        self.assertNotIn("volume", result)

    def test_total_is_not_an_issue(self):
        result = extract_issue([page(1, line("政治学研究"), line("总第26期", 66))])
        self.assertEqual(result["total_issue"], "26")
        self.assertNotIn("issue", result)
        self.assertNotIn("year", result)

    def test_separate_publication_month_and_volume(self):
        result = extract_issue([
            page(1, line("第 30 卷 第 04 期"), line("云海大学学报（社会科学版）", 32, 190),
                 line("2034 年 7 月", 48), line("Vol.30 No.4", 48, 430)),
        ])
        self.assertEqual(result["venue"], "云海大学学报（社会科学版）")
        self.assertEqual(result["volume"], "30")
        self.assertEqual(result["issue"], "4")
        self.assertEqual(result["year"], "2034")

    def test_month_and_lone_number_cannot_supply_issue(self):
        result = extract_issue([page(1, line("2032 年 09 月"), line("2032.10", 740))])
        self.assertNotIn("year", result)
        self.assertNotIn("issue", result)

    def test_two_histories_never_supply_formal_year(self):
        result = extract_issue([
            page(1, line("网络首发时间：2033-01-03 14:22:00"),
                 line("［收稿日期］", 719), line("2031⁃3⁃9 ；修改日期：2032-05-11", 719, 123)),
        ])
        self.assertEqual(result["online_date"], "2033-01-03")
        self.assertEqual(result["received_date"], "2031-03-09")
        self.assertNotIn("year", result)
        self.assertNotIn("issue", result)

    def test_invalid_dates_and_other_labels(self):
        result = extract_issue([
            page(1, line("收稿日期：2031年2月29日"), line("网络首发日期：2031/13/10", 48),
                 line("引用日期：2031-01-15，录用时间：2030-9-5", 500)),
        ])
        self.assertNotIn("online_date", result)
        self.assertNotIn("received_date", result)

    def test_only_authorized_doi_families_and_no_suffix_inference(self):
        result = extract_issue([], "10.20077/J.CNKI.11-1262/F.2032.01.009")
        self.assertEqual(result["venue"], "中国农村经济")
        self.assertIn("DOI", result["provenance"]["venue"])
        self.assertNotIn("issue", result)
        self.assertNotIn("year", result)
        self.assertNotIn("venue", extract_issue([], "10.20077/j.cnki.11-1262/fx.2032.001"))

    def test_vertical_title_and_article_identifier(self):
        result = extract_issue([
            page(1, line("文章编号：1009—2382（2034）07—0031—09", 300)),
            page(2, *(line(ch, 400 + i * 10, 550) for i, ch in enumerate("现代经济探讨"))),
        ], "10.13891/j.cnki.mer.2034.07.013")
        self.assertEqual(result["venue"], "现代经济探讨")
        self.assertIn("侧栏", result["provenance"]["venue"])
        self.assertEqual(result["issue"], "7")
        self.assertIn("文章编号", result["provenance"]["year"])
        self.assertEqual(result["conflicts"], {})

    def test_only_explicit_article_identifier_can_identify_issn(self):
        data = "1001-862X(2032)03-0005-11"
        unknown = extract_issue([page(1, line(data, 520))])
        self.assertNotIn("venue", unknown)
        known = extract_issue([page(1, line("【文章编号】" + data, 520))])
        self.assertEqual(known["venue"], "江淮论坛")
        self.assertIn("ISSN", known["provenance"]["venue"])

    def test_conflicting_sources_do_not_create_a_single_fact(self):
        result = extract_issue([
            page(1, line("中国行政管理"), line("2033年第6期", 750),
                 line("文章编号:1006-0863(2033)03-0001-09", 358)),
        ], "10.19744/j.cnki.11-1235/f.2033.033")
        self.assertEqual(set(result["conflicts"]["issue"]), {"6", "3"})
        self.assertEqual(set(result["conflicts"]["venue"]), {"管理世界", "中国行政管理"})
        self.assertNotIn("venue", result)
        self.assertNotIn("issue", result["provenance"])
        self.assertEqual(result["year"], "2033")

    def test_reference_rows_and_running_article_titles_are_not_imprints(self):
        result = extract_issue([
            page(1, line("政治学研究中的田野方法"), line("回顾《管理世界》2030年第7期", 64),
                 line("社会学研究", 301), line("2031年第4期", 348)),
            page(21, line("[8]《中国行政管理》2030年第3期"),
                 line("社会学研究, 2032, 22(1):32-41.", 758)),
        ])
        self.assertEqual(result, {"conflicts": {}, "provenance": {}})

    def test_explicit_citation_is_not_an_arbitrary_reference(self):
        result = extract_issue([
            page(1, line("本文引用格式：某人. 平原调查[J]. 地方治理评论,", 487),
                 line("2034, 23(05): 17-32.", 504),
                 line("其他作者. 另一调查[J]. 社会学研究, 2010, 12(01): 1-9.", 550)),
        ])
        self.assertEqual(result["venue"], "地方治理评论")
        self.assertEqual(result["year"], "2034")
        self.assertEqual(result["issue"], "5")
        self.assertEqual(result["volume"], "23")
        self.assertNotIn("某人", str(result))
        self.assertEqual(result["conflicts"], {})

    def test_bilingual_duplicate_header(self):
        result = extract_issue([
            page(2, line("政治学研究"), line("2036 年 第2期", 35, 330)),
            page(14, line("No. 2, 2036")),
        ])
        self.assertEqual(result["venue"], "政治学研究")
        self.assertEqual(result["year"], "2036")
        self.assertEqual(result["issue"], "2")
        self.assertEqual(result["conflicts"], {})

    def test_cover_history_labels_on_separate_rows(self):
        result = extract_issue([
            page(1, line("网络首发日期：", 165), line("2033-06-19", 183),
                 line("【收稿时间】", 232), line("2032年2月29日", 250)),
        ])
        self.assertEqual(result["online_date"], "2033-06-19")
        self.assertEqual(result["received_date"], "2032-02-29")
        self.assertNotIn("year", result)

    def test_split_history_needs_an_immediately_adjacent_date(self):
        result = extract_issue([
            page(1, line("在线首发时间：", 165), line("暂未排期", 181), line("2033-06-19", 197),
                 line("收稿时间", 303), line("2031-01-05", 679)),
        ])
        self.assertNotIn("online_date", result)
        self.assertNotIn("received_date", result)

    def test_bibliography_and_explicit_entries_do_not_supply_article_ids(self):
        article = "文章编号：1006-0863(2033)08-0045-12"
        for pages in (
            [page(1, line("[6] 陈乙.调查综述[J]. " + article, 150))],
            [page(1, line("案例文章编号：1006-0863(2033)08-0045-12", 150))],
            [page(1, line("参考文献", 403)), page(2, line(article, 150),
                  line("网络首发日期：2032-07-15", 167))],
            [page(3, line("参考文献", 500), line("《政治学研究》2032年第4期", 740))],
            [page(5, line("参考资料", 567)), page(6, line("《政治学研究》2032年第4期", 40))],
        ):
            with self.subTest(pages=pages):
                self.assertEqual(extract_issue(pages), {"conflicts": {}, "provenance": {}})

    def test_running_margins_survive_start_of_bibliography(self):
        result = extract_issue([
            page(1, line("中国行政管理", 35), line("参考文献", 290),
                 line("2033年第8期", 750)),
            page(2, line("[6] 某文[J]. 文章编号:1006-0863(2010)03-0011-10", 100),
                 line("2033年第8期", 750)),
        ])
        self.assertEqual(result["venue"], "中国行政管理")
        self.assertEqual(result["issue"], "8")
        self.assertEqual(result["year"], "2033")
        self.assertEqual(result["conflicts"], {})

    def test_running_head_and_total_remain_visible_after_bibliography(self):
        result = extract_issue([
            page(1, line("参考文献", 500)),
            page(2, line("政治学研究", 33), line("2033年第3期", 33, 432),
                 line("2033年第3期 总第219期", 745)),
        ])
        self.assertEqual(result["venue"], "政治学研究")
        self.assertEqual(result["total_issue"], "219")
        self.assertEqual(result["issue"], "3")

    def test_split_date_cannot_borrow_a_different_column(self):
        for x, left, right in ((400, 0, 0), (135, 1, 2), (400, 1, 2)):
            with self.subTest(x=x, left=left, right=right):
                result = extract_issue([
                    page(1, line("收稿日期：", 425, 50, left), line("2033-02-08", 425, x, right),
                         line("网络首发日期：", 460, 50, left), line("2033-08-02", 478, x, right)),
                ])
                self.assertNotIn("received_date", result)
                self.assertNotIn("online_date", result)

    def test_disagreeing_citation_blocks_on_one_page(self):
        result = extract_issue([
            page(1, line("引用格式：李甲. 河岸调查研究[J]. 城市观察,2031,10(2):12-19.", 260),
                 line("建议引用：李甲. 河岸调查研究[J]. 城市观察,2032,11(1):53-60.", 280)),
        ])
        self.assertEqual(result["venue"], "城市观察")
        for key, values in (("year", {"2031", "2032"}), ("volume", {"10", "11"}), ("issue", {"2", "1"})):
            self.assertEqual(set(result["conflicts"][key]), values)
            self.assertNotIn(key, result)
            self.assertNotIn(key, result["provenance"])

    def test_single_page_masthead_supports_footer_after_references(self):
        result = extract_issue([
            page(1, line("中国行政管理", 30), line("参考文献", 245),
                 line("[2] 短文[J]. 其他刊名, 2030(3):34-45.", 570),
                 line("2037年第2期", 750)),
        ])
        self.assertEqual(result["year"], "2037")
        self.assertEqual(result["issue"], "2")

    def test_wrapped_reference_entry_without_section_label(self):
        result = extract_issue([
            page(1, line("[2] 某人.采集记录[J].其他学刊,", 320),
                 line("文章编号：1006-0863(2033)08-0045-12", 338)),
        ])
        self.assertNotIn("year", result)
        self.assertNotIn("venue", result)
