using System.ComponentModel;
using System.Drawing;
using System.Windows.Forms;

namespace GrounderFixture;

internal static class Program
{
    [STAThread]
    private static void Main()
    {
        ApplicationConfiguration.Initialize();
        Application.Run(new MainForm());
    }
}

internal sealed class MainForm : Form
{
    private readonly TextBox textField;
    private readonly CheckBox checkbox;
    private readonly RadioButton radioAlpha;
    private readonly RadioButton radioBeta;
    private readonly ComboBox popup;
    private readonly TreeView outline;
    private readonly ListView rows;
    private readonly Label statusLabel;

    public MainForm()
    {
        Text = "GrounderFixture";
        StartPosition = FormStartPosition.CenterScreen;
        ClientSize = new Size(700, 680);
        FormBorderStyle = FormBorderStyle.Sizable;
        MaximizeBox = true;
        MinimizeBox = true;

        var menu = new MenuStrip();
        var fixtureMenu = new ToolStripMenuItem("Fixture");
        var markReady = new ToolStripMenuItem("Mark Ready");
        markReady.Click += (_, _) => MarkReady();
        var openSheet = new ToolStripMenuItem("Open Fixture Sheet");
        openSheet.Click += (_, _) => OpenFixtureSheet();
        fixtureMenu.DropDownItems.Add(markReady);
        fixtureMenu.DropDownItems.Add(openSheet);
        menu.Items.Add(fixtureMenu);
        MainMenuStrip = menu;
        Controls.Add(menu);

        var layout = new TableLayoutPanel
        {
            Dock = DockStyle.Fill,
            Padding = new Padding(16, 30, 16, 16),
            ColumnCount = 1,
            RowCount = 11,
            AutoSize = false,
        };
        layout.ColumnStyles.Add(new ColumnStyle(SizeType.Percent, 100F));
        Controls.Add(layout);
        layout.BringToFront();
        menu.BringToFront();

        layout.Controls.Add(new Label { Text = "Text input", AutoSize = true }, 0, 0);
        textField = new TextBox
        {
            AccessibleName = "Fixture text",
            AccessibleDescription = "Editable fixture text field",
            Width = 300,
            Dock = DockStyle.Left,
        };
        layout.Controls.Add(textField, 0, 1);

        checkbox = new CheckBox
        {
            Text = "Enable fixture mode",
            AccessibleName = "Enable fixture mode",
            AutoSize = true,
        };
        layout.Controls.Add(checkbox, 0, 2);

        radioAlpha = new RadioButton
        {
            Text = "Choice Alpha",
            AccessibleName = "Choice Alpha",
            Checked = true,
            AutoSize = true,
        };
        radioBeta = new RadioButton
        {
            Text = "Choice Beta",
            AccessibleName = "Choice Beta",
            AutoSize = true,
        };
        var radioPanel = new FlowLayoutPanel
        {
            AutoSize = true,
            FlowDirection = FlowDirection.LeftToRight,
            WrapContents = false,
        };
        radioPanel.Controls.Add(radioAlpha);
        radioPanel.Controls.Add(radioBeta);
        layout.Controls.Add(radioPanel, 0, 3);

        layout.Controls.Add(new Label { Text = "Popup", AutoSize = true }, 0, 4);
        popup = new ComboBox
        {
            AccessibleName = "Fixture popup",
            DropDownStyle = ComboBoxStyle.DropDownList,
            Width = 220,
        };
        popup.Items.AddRange(new object[] { "Popup One", "Popup Two", "Popup Three" });
        popup.SelectedIndex = 0;
        layout.Controls.Add(popup, 0, 5);

        layout.Controls.Add(new Label { Text = "Expandable outline", AutoSize = true }, 0, 6);
        outline = new TreeView
        {
            AccessibleName = "Fixture outline",
            Dock = DockStyle.Fill,
            Height = 120,
        };
        var parent = new TreeNode("Fixture parent");
        parent.Nodes.Add(new TreeNode("Fixture child one"));
        parent.Nodes.Add(new TreeNode("Fixture child two"));
        outline.Nodes.Add(parent);
        outline.Nodes.Add(new TreeNode("Fixture sibling"));
        layout.Controls.Add(outline, 0, 7);

        layout.Controls.Add(new Label { Text = "50-row table", AutoSize = true }, 0, 8);
        rows = new ListView
        {
            AccessibleName = "Fixture rows",
            View = View.Details,
            FullRowSelect = true,
            MultiSelect = false,
            GridLines = true,
            Dock = DockStyle.Fill,
            Height = 180,
        };
        rows.Columns.Add("Name", 300);
        rows.Columns.Add("Value", 160);
        for (var index = 1; index <= 50; index++)
        {
            var item = new ListViewItem($"Fixture row {index}");
            item.SubItems.Add(index.ToString());
            rows.Items.Add(item);
        }
        layout.Controls.Add(rows, 0, 9);

        var bottomPanel = new FlowLayoutPanel
        {
            Dock = DockStyle.Fill,
            FlowDirection = FlowDirection.LeftToRight,
            WrapContents = false,
            AutoSize = true,
        };
        var sheetButton = new Button
        {
            Text = "Open Fixture Sheet",
            AccessibleName = "Open Fixture Sheet",
            AutoSize = true,
        };
        sheetButton.Click += (_, _) => OpenFixtureSheet();
        bottomPanel.Controls.Add(sheetButton);
        statusLabel = new Label
        {
            Text = "Status: initial",
            AccessibleName = "Fixture status",
            AutoSize = true,
            Padding = new Padding(16, 7, 0, 0),
        };
        bottomPanel.Controls.Add(statusLabel);
        layout.Controls.Add(bottomPanel, 0, 10);

        for (var row = 0; row < layout.RowCount; row++)
        {
            layout.RowStyles.Add(new RowStyle(row is 7 or 9 ? SizeType.Percent : SizeType.AutoSize, row is 7 or 9 ? 50F : 0F));
        }

        AcceptButton = null;
        CancelButton = null;
        Shown += (_, _) => textField.Focus();
    }

    private void MarkReady()
    {
        statusLabel.Text = "Status: ready";
    }

    private void OpenFixtureSheet()
    {
        using var dialog = new Form
        {
            Text = "Fixture Modal Sheet",
            StartPosition = FormStartPosition.CenterParent,
            ClientSize = new Size(330, 145),
            FormBorderStyle = FormBorderStyle.FixedDialog,
            MaximizeBox = false,
            MinimizeBox = false,
            ShowInTaskbar = false,
        };
        var label = new Label
        {
            Text = "Fixture modal sheet",
            AutoSize = true,
            Location = new Point(82, 28),
        };
        var close = new Button
        {
            Text = "Close Sheet",
            AccessibleName = "Close Sheet",
            AutoSize = true,
            Location = new Point(112, 72),
            DialogResult = DialogResult.OK,
        };
        dialog.Controls.Add(label);
        dialog.Controls.Add(close);
        dialog.AcceptButton = close;
        dialog.ShowDialog(this);
    }

    protected override void OnClosing(CancelEventArgs e)
    {
        statusLabel.Text = "Status: closing";
        base.OnClosing(e);
    }
}
