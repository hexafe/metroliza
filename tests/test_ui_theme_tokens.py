import unittest

from metroliza.ui import ui_theme_tokens


class TestUiThemeTokens(unittest.TestCase):
    def test_resolve_base_row_background_fallback_is_stable(self):
        self.assertEqual(ui_theme_tokens.resolve_base_row_background(None), '#FFFFFF')

    def test_themed_group_palette_is_stable_for_light_mode(self):
        palette = ui_theme_tokens.themed_group_palette(dark_mode=False)
        self.assertEqual(palette[:3], ['#FDE2E4', '#E2ECE9', '#E8E8FF'])

    def test_themed_group_palette_is_stable_for_dark_mode(self):
        palette = ui_theme_tokens.themed_group_palette(dark_mode=True)
        self.assertEqual(palette[:3], ['#B49C9E', '#9DA5A3', '#A1A1B5'])

    def test_generated_group_color_is_stable_across_modes(self):
        self.assertEqual(ui_theme_tokens.generate_group_color(8, dark_mode=False), '#EEDBD4')
        self.assertEqual(ui_theme_tokens.generate_group_color(8, dark_mode=True), '#A99892')

    def test_selected_row_background_override_softens_aggressive_highlight(self):
        self.assertEqual(ui_theme_tokens.selected_row_background_override('#112233'), '#3B6B9B')

    def test_selected_row_background_override_fallback_is_less_aggressive(self):
        self.assertEqual(ui_theme_tokens.selected_row_background_override(None), '#5E88AD')

    def test_visual_theme_tokens_are_restrained_desktop_palette(self):
        self.assertEqual(ui_theme_tokens.WINDOW_BACKGROUND, '#F6F8FA')
        self.assertEqual(ui_theme_tokens.SURFACE_BACKGROUND, '#FFFFFF')
        self.assertEqual(ui_theme_tokens.ACCENT_PRIMARY, '#256D85')
        self.assertEqual(ui_theme_tokens.STATUS_COLORS['warning'], ('#B7791F', '#FFF6E5'))

    def test_dark_theme_tokens_keep_dark_surfaces_and_light_text(self):
        palette = ui_theme_tokens.theme_tokens(dark_mode=True)
        self.assertEqual(ui_theme_tokens.ideal_text_color(palette['WINDOW_BACKGROUND']), '#FFFFFF')
        self.assertEqual(ui_theme_tokens.ideal_text_color(palette['SURFACE_BACKGROUND']), '#FFFFFF')
        self.assertEqual(ui_theme_tokens.ideal_text_color(palette['TEXT_PRIMARY']), '#000000')

    def test_light_theme_tokens_preserve_existing_defaults(self):
        palette = ui_theme_tokens.theme_tokens(dark_mode=False)
        self.assertEqual(palette['WINDOW_BACKGROUND'], ui_theme_tokens.WINDOW_BACKGROUND)
        self.assertEqual(palette['SURFACE_BACKGROUND'], ui_theme_tokens.SURFACE_BACKGROUND)
        self.assertEqual(palette['ACCENT_PRIMARY'], ui_theme_tokens.ACCENT_PRIMARY)


if __name__ == '__main__':
    unittest.main()
