"""Synthetic page geometry only. These do not open a real library or PDF."""

import unittest

from paper_rag.journal_byline import clean_pdf_author, extract_byline, is_placeholder
from paper_rag.pdf_layout import Line


def line(text, y, size=10, x=100):
    return Line(text, (x, y - size, x + size * len(text), y), size, 0, baseline=y)


def page(*lines, number=1):
    return number, list(lines), 600, 800


def article(*lines, number=1):
    return page(
        *lines, line("［摘 要］合成示例。", 330), line("关键词：海湾", 355),
        line("一、引言", 380), line("通篇均为测试句。", 400), number=number,
    )


class JournalBylineTest(unittest.TestCase):
    def test_split_glyphs_superscripts_subtitle_and_out_of_order_objects(self):
        sheet = article(
            line("《海湾志》中的航线：", 100, 22),
            line("港口与灯塔∗", 130, 22),
            line("———以 A 市为例", 157, 14),
            line("余", 190, 13, 160), line("舟", 190, 13, 186),
            line("２，欧阳", 184, 7, 200), line("雨", 190, 13, 244),
            line("1,3，周", 190, 13, 259), line("帆", 190, 13, 323),
            line("（1. 海湾大学，海湾市 000000）", 222),
            line("作者简介：余舟，讲师。指导教师：李山。", 260),
        )
        data = extract_byline([sheet], "文件_林风.pdf", {"author": "作者", "title": "标题"})
        self.assertEqual(data["title"], "《海湾志》中的航线：港口与灯塔——以A市为例")
        self.assertEqual(data["author"], "余舟、欧阳雨、周帆")
        self.assertEqual(data["conflicts"], {})
        self.assertIn("第1页", data["provenance"]["author"])

    def test_author_names_with_affiliations_footnotes_and_order(self):
        sheet = article(
            line("谁守望灯塔？※ ①", 100, 22),
            line("郑 舟　（海湾大学，海湾 000001）", 156),
            line("罗星华（海湾学院，海湾 000002）", 171),
            line("张晨（通讯作者），许 青", 187),
            line("通讯作者：林林，电子邮箱", 220),
        )
        data = extract_byline([sheet], "not-available.pdf", {})
        self.assertEqual(data["title"], "谁守望灯塔？")
        self.assertEqual(data["author"], "郑舟、罗星华、张晨、许青")

    def test_cnki_cover_and_full_article_byline(self):
        cover = page(
            line("期刊网络首发", 80, 23),
            line("题 目：灯塔的换班制度", 130, 12),
            line("作 者：", 162),
            line("高明，白依", 177),
            line("引用格式：高明，白依，等．灯塔的换班制度［J/OL］．示例刊", 240),
        )
        text = article(
            line("灯塔的换班制度", 124, 20),
            line("高 明¹，白依²，罗 甲³", 171, 13), number=2,
        )
        result = extract_byline([cover, text], "副本.pdf", None)
        self.assertEqual(result["title"], "灯塔的换班制度")
        self.assertEqual(result["author"], "高明、白依、罗甲")
        self.assertIn("第2页", result["provenance"]["author"])
        self.assertEqual(result["conflicts"], {"author": ["高明、白依"]})

    def test_cover_alone_and_suggested_citation(self):
        cover = page(
            line("网络首发日期：2035年8月1日", 120),
            line("引用本文：林星辰，云帆．", 170),
            line("渔船如何靠岸？[J/OL]．虚构刊物，2035", 190),
        )
        result = extract_byline([cover], "file.pdf", {})
        self.assertEqual(result["author"], "林星辰、云帆")
        self.assertEqual(result["title"], "渔船如何靠岸？")
        self.assertIn("建议引用", result["provenance"]["title"])

    def test_preceding_signature_needs_corroboration(self):
        sheet = article(line("沈 宁　陶佳", 86), line("海湾的潮汐变化", 140, 22))
        result = extract_byline([sheet], "海湾的潮汐变化_沈宁.pdf", {})
        self.assertEqual(result["author"], "沈宁、陶佳")
        self.assertNotIn("author", extract_byline([sheet], "临时副本.pdf", {}))

    def test_ignore_title_filename_and_author_metadata_without_page_evidence(self):
        sheet = article(
            line("港口工人的夜班", 135, 21), line("作者简介：古枫（教师），赵欣。", 210),
            line("通讯作者：史妙", 253), line("导师：袁新", 274),
        )
        out = extract_byline([sheet], "换班_古枫.pdf", {"author": "古枫"})
        self.assertEqual(out["title"], "港口工人的夜班")
        self.assertNotIn("author", out)
        self.assertNotIn("title", extract_byline([], "换班_古枫.pdf", {"title": "换班"}))

    def test_no_article_or_reference_list_clues(self):
        for sheet in (
            page(line("灯塔与港口", 90, 20), line("吴飞 著", 155), line("晨星出版社", 230)),
            page(line("灯塔与港口", 90, 20), line("吴飞", 155), line("ISBN 0-00", 240)),
            article(line("硕士学位论文", 70), line("灯塔与港口", 100, 22), line("吴飞", 170)),
            article(line("The Life of a Lighthouse", 90, 24), line("Alice Jones", 155)),
            page(line("参考文献", 80, 20), line("［1］吴飞．灯塔与港口[J]．晨星，2030", 120)),
            page(line("灯塔与港口", 90, 20), line("吴飞", 155)),
        ):
            data = extract_byline([sheet], "灯塔与港口_吴飞.pdf", {"author": "吴飞"})
            self.assertNotIn("author", data)
            self.assertNotIn("title", data)

    def test_labeled_author_without_labeled_title(self):
        sheet = article(
            line("2018年海湾的港口服务", 90, 20),
            line("作者：高山、方扬，海湾大学，海湾市 000000", 150, 13),
        )
        data = extract_byline([sheet], "刊文.pdf", {})
        self.assertEqual(data["title"], "2018年海湾的港口服务")
        self.assertEqual(data["author"], "高山、方扬")

    def test_conflicting_citation_does_not_supply_missing_author(self):
        sheet = article(
            line("海湾居民的日常", 90, 21),
            line("引用格式：徐春．夜班工人的出行选择[J]．合成测试", 250),
        )
        data = extract_byline([sheet], "刊文.pdf", {})
        self.assertEqual(data["title"], "海湾居民的日常")
        self.assertNotIn("author", data)
        self.assertEqual(data["conflicts"], {"title": ["夜班工人的出行选择"]})

    def test_postal_code_and_city_fragments(self):
        for byline in (
            "云星  林飞 （海湾学院，海湾 000001）",
            "云星、林飞  海湾  海湾学院，海湾 000001",
            "云星、林飞  海湾 000001",
            "云星（海湾学院） 林飞（白帆大学）",
            "云星；林飞  通讯作者：姜林",
        ):
            data = extract_byline(
                [article(line("守塔人的交班", 116, 20), line(byline, 163, 12))], "测试.pdf", {}
            )
            self.assertEqual(data.get("author"), "云星、林飞", byline)

    def test_personal_contact_or_path_is_not_a_printed_field(self):
        sheet = article(
            line("题名：/临时目录/个人资料.pdf", 100, 20),
            line("作者：联系人，lin@example.test", 150),
            line("作者简介：林泽，电话：00000000000", 180),
        )
        data = extract_byline([sheet], "/文献/资料_林泽.pdf", {"title": "个人资料"})
        self.assertEqual(data, {"provenance": {}, "conflicts": {}})

    def test_two_independent_articles_are_not_one_signature(self):
        sheet = page(
            line("河流流域社区治理", 80, 18, 45), line("山岭水利共管机制", 80, 18, 336),
            line("林乙", 120, 12, 90), line("叶丙", 120, 12, 380),
            line("摘要：左栏。", 155, 10, 45), line("摘要：右栏。", 155, 10, 336),
            line("关键词：一", 188, 10, 45), line("关键词：二", 188, 10, 336),
        )
        data = extract_byline([sheet], "合刊.pdf", {})
        self.assertNotIn("title", data)
        self.assertNotIn("author", data)

    def test_same_font_byline_and_short_title_ending(self):
        sheet = article(line("河流流域社区治理", 80, 18), line("李明", 106, 18))
        result = extract_byline([sheet], "副本.pdf", {})
        self.assertEqual(result["title"], "河流流域社区治理")
        self.assertEqual(result["author"], "李明")
        for head, tail in (("社区治理的新", "路径"), ("部门协作与", "分工"),
                           ("围绕山间河流展开的协作", "成本")):
            with self.subTest(tail=tail):
                result = extract_byline(
                    [article(line(head, 80, 18), line(tail, 106, 18), line("李明", 140, 12))],
                    "副本.pdf", {},
                )
                self.assertEqual(result["title"], head + tail)
                self.assertEqual(result["author"], "李明")

    def test_weak_fallback_author_noise_is_not_presented_as_a_signature(self):
        for value in (
            "作者", "Author", "张一、通讯作", "通信作者：叶乙", "张一、北京、叶乙",
            "张一、湖北、武汉", "示例大学，海湾 000000", "张一、公共学院", "海湾市、林青",
            "张一、海湾 １０００００", "张一；联系邮箱 xy@example.test",
        ):
            self.assertEqual(clean_pdf_author(value), "", value)
        for value in (
            "任海、张兰、吴霞", "欧阳明", "陈京华", "李南京", "萨力·买提",
            "Smith, J.; Mary O'Neil", "John Smith and Émile Martin", "海岸调查课题组",
        ):
            self.assertEqual(clean_pdf_author(" " + value + " "), value)

    def test_template_values_do_not_hide_real_fields(self):
        for text in (
            None, "题名", "中文标题", "作者姓名", " Ｔｉｔｌｅ ", "AUTHORS",
            "无标题", "无标题文档", "Author 1", "Document1", "Microsoft Word - 文档1",
            "Your Title Here", "Untitled-4", "Enter Author Name",
        ):
            self.assertTrue(is_placeholder(text), text)
        for text in ("作者如何写作？", "标题与叙事", "An Untitled Novel", "Author Index",
                     "许作", "张文", "Authorial Intent"):
            self.assertFalse(is_placeholder(text), text)


if __name__ == "__main__":
    unittest.main()
