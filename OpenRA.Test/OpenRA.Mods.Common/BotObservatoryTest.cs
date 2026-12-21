#region Copyright & License Information
/*
 * Copyright (c) The OpenRA Developers and Contributors
 * This file is part of OpenRA, which is free software. It is made
 * available to you under the terms of the GNU General Public License
 * as published by the Free Software Foundation, either version 3 of
 * the License, or (at your option) any later version. For more
 * information, see COPYING.
 */
#endregion

using System.IO;
using NUnit.Framework;
using OpenRA.Mods.Common.Traits;

namespace OpenRA.Test
{
	[TestFixture]
	sealed class BotObservatoryTest
	{
		[Test]
		public void AnExclusiveFileHoldIsTreatedAsCheckpointContention()
		{
			var path = Path.GetTempFileName();
			try
			{
				using var held = File.Open(path, FileMode.Open, FileAccess.ReadWrite, FileShare.None);
				var error = Assert.Throws<IOException>(() => File.Create(path).Dispose());
				Assert.That(BotObservatory.IsCheckpointFileContention(error), Is.True);
			}
			finally
			{
				File.Delete(path);
			}
		}

		[Test]
		public void OrdinaryFileIoErrorsAreNotTreatedAsCheckpointContention()
		{
			Assert.That(BotObservatory.IsCheckpointFileContention(new IOException("File write failed")), Is.False);
		}
	}
}
